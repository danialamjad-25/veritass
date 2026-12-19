"""Cross-search tests with stubbed search-result fixtures (no network).

Run: python -m unittest discover -s tests -v
"""
import json
import os
import unittest
from urllib.parse import quote_plus

os.environ["VERITAS_SEARCH_MIN_INTERVAL"] = "0"

from app.adapters import github_adapter, search_adapter

IDENTITY = {
    "full_name": "Ali Hassan", "city": "Lahore", "country": "Pakistan",
    "current_title": "Backend Engineer",
    "employers": [{"org": "ShopSphere", "role": "Backend Engineer",
                   "start": "2022-01", "end": "Present"}],
    "education": [{"institution": "University of Engineering and Technology",
                   "degree": "BS Software Engineering", "start": "2018",
                   "end": "2022"}],
    "emails": ["ali.hassan@example.com"], "links": [], "handles": [],
    "declared_profiles": [
        {"platform": p, "state": "nothing", "username": "", "url": ""}
        for p in ("LinkedIn", "GitHub", "Instagram", "Facebook", "X")],
}


def ddg_page(results):
    blocks = []
    for title, url, snippet in results:
        wrapped = "//duckduckgo.com/l/?uddg=" + quote_plus(url)
        blocks.append(
            f'<div class="result results_links"><h2>'
            f'<a class="result__a" href="{wrapped}">{title}</a></h2>'
            f'<a class="result__snippet">{snippet}</a></div>')
    return "<html><body>" + "".join(blocks) + "</body></html>"


DDG_FIXTURES = {
    "linkedin.com": [
        ("Ali Hassan - Backend Engineer at ShopSphere | LinkedIn",
         "https://pk.linkedin.com/in/ali-hassan-dev",
         "Backend Engineer at ShopSphere · Lahore, Pakistan · "
         "University of Engineering and Technology 2022"),
        ("Ali Hassan - Sales Manager | LinkedIn",
         "https://www.linkedin.com/in/ali-hassan-sales",
         "Sales Manager · Karachi, Pakistan"),
        ("ShopSphere | LinkedIn", "https://www.linkedin.com/company/shopsphere",
         "Company page"),
    ],
    "instagram.com": [
        ("Ali Hassan (@ali.hassan.dev) • Instagram",
         "https://www.instagram.com/ali.hassan.dev/",
         "Backend Engineer · ShopSphere · Lahore"),
        ("A post", "https://www.instagram.com/p/ABC123/", "photo"),
    ],
    "facebook.com": [
        ("Ali Hassan | Facebook", "https://www.facebook.com/ali.hassan.lhr",
         "Works at ShopSphere · Lives in Lahore, Pakistan"),
        ("Group", "https://www.facebook.com/groups/12345", "group"),
    ],
    "x.com": [
        ("Ali Hassan (@alihassan_dev) / X", "https://x.com/alihassan_dev",
         "Backend Engineer at ShopSphere, Lahore, Pakistan"),
    ],
    "github.com": [
        ("ali-hassan-dev (Ali Hassan) · GitHub",
         "https://github.com/ali-hassan-dev", "Backend Engineer, Lahore"),
    ],
}

PROFILE_META = ('<html><head><title>Ali Hassan</title>'
                '<meta property="og:image" content="https://cdn.example.com/ali.jpg">'
                '<meta property="og:description" content="Backend Engineer at '
                'ShopSphere, Lahore, Pakistan"></head></html>')


def stub_safe_get_factory(blocked=False):
    def stub(url, headers=None, timeout=6.0, conn=None, cache_key=None):
        if "duckduckgo.com" in url:
            if blocked:
                return 403, "captcha", url, ""
            for domain, results in DDG_FIXTURES.items():
                if quote_plus(f"site:{domain}") in url or f"site%3A{domain}" in url \
                        or domain in url:
                    return 200, ddg_page(results), url, ""
            return 200, ddg_page([]), url, ""
        if "bing.com" in url:
            if blocked:
                return 200, "<html>captcha - verify you are human</html>", url, ""
            return 200, ddg_page([]), url, ""
        # profile metadata enrichment
        return 200, PROFILE_META, url, ""
    return stub


class CrossSearchQueriesTest(unittest.TestCase):
    def test_queries_use_name_work_city_country_university_year(self):
        plan = search_adapter.cross_search_queries(IDENTITY)
        self.assertEqual([p["platform"] for p in plan],
                         ["LinkedIn", "GitHub", "Instagram", "Facebook", "X"])
        primary, fallback = plan[0]["queries"]
        for token in ('"Ali Hassan"', '"ShopSphere"', "Backend Engineer",
                      "Lahore", "Pakistan", "site:linkedin.com"):
            self.assertIn(token, primary)
        for token in ('"University of Engineering and Technology"', "2022"):
            self.assertIn(token, fallback)

    def test_declared_platform_is_not_cross_searched(self):
        identity = dict(IDENTITY, declared_profiles=[
            {"platform": "LinkedIn", "state": "username",
             "username": "ali-hassan", "url": "https://www.linkedin.com/in/ali-hassan"}])
        platforms = [p["platform"] for p in search_adapter.cross_search_queries(identity)]
        self.assertNotIn("LinkedIn", platforms)


class CanonicalUrlTest(unittest.TestCase):
    def test_profile_urls_only(self):
        cases = [
            ("LinkedIn", "https://pk.linkedin.com/in/ali-hassan?trk=x",
             "https://www.linkedin.com/in/ali-hassan"),
            ("LinkedIn", "https://www.linkedin.com/company/acme", ""),
            ("GitHub", "https://github.com/ali-dev/repo", "https://github.com/ali-dev"),
            ("GitHub", "https://github.com/topics/python", ""),
            ("Instagram", "https://www.instagram.com/p/ABC/", ""),
            ("Instagram", "https://www.instagram.com/ali.dev/",
             "https://www.instagram.com/ali.dev"),
            ("Facebook", "https://www.facebook.com/groups/1", ""),
            ("Facebook", "https://www.facebook.com/profile.php?id=123",
             "https://www.facebook.com/profile.php?id=123"),
            ("X", "https://twitter.com/alihassan/status/1", "https://x.com/alihassan"),
            ("X", "https://x.com/explore", ""),
        ]
        for platform, url, expected in cases:
            self.assertEqual(
                search_adapter.canonical_profile_url(platform, url), expected, url)


class ZeroKeySearchTest(unittest.TestCase):
    def setUp(self):
        self.original = search_adapter.safe_get

    def tearDown(self):
        search_adapter.safe_get = self.original

    def test_nothing_declared_returns_ranked_profiles_per_platform(self):
        search_adapter.safe_get = stub_safe_get_factory()
        results = search_adapter.run(IDENTITY, {}, conn=None)
        self.assertEqual(len(results), 5)
        self.assertTrue(all(r.status == "HIT" for r in results), results)
        by_platform = {}
        for result in results:
            for persona in result.personas:
                by_platform.setdefault(persona["platform"], []).append(persona)
        self.assertEqual(set(by_platform),
                         {"LinkedIn", "GitHub", "Instagram", "Facebook", "X"})
        linkedin = by_platform["LinkedIn"]
        self.assertEqual(len(linkedin), 2)  # company page filtered out
        top = linkedin[0]
        self.assertEqual(top["url"], "https://www.linkedin.com/in/ali-hassan-dev")
        self.assertEqual(top["found_via"], "cross-search")
        self.assertIn("Employer: ShopSphere", top["anchor_hits"])
        self.assertIn("City: Lahore", top["anchor_hits"])
        self.assertEqual(top["avatar_url"], "https://cdn.example.com/ali.jpg")
        self.assertEqual(by_platform["Instagram"][0]["handle"], "ali.hassan.dev")

    def test_blocked_zero_key_search_is_unchecked_with_reason(self):
        search_adapter.safe_get = stub_safe_get_factory(blocked=True)
        results = search_adapter.run(IDENTITY, {}, conn=None)
        self.assertTrue(all(r.status == "UNCHECKED" for r in results))
        self.assertTrue(all("blocked" in r.reason.lower() for r in results))
        self.assertTrue(all(not r.personas for r in results))

    def test_bing_fallback_parses_results(self):
        page = ('<li class="b_algo"><h2><a href="https://www.linkedin.com/in/ali-hassan-dev">'
                "Ali Hassan - ShopSphere | LinkedIn</a></h2>"
                "<p>Backend Engineer at ShopSphere, Lahore, Pakistan</p></li>")
        hits = search_adapter.parse_bing_html(page)
        self.assertEqual(hits[0][1], "https://www.linkedin.com/in/ali-hassan-dev")
        self.assertIn("ShopSphere", hits[0][2])


class GitHubSearchTest(unittest.TestCase):
    def setUp(self):
        self.original = github_adapter.safe_get

    def tearDown(self):
        github_adapter.safe_get = self.original

    def test_nothing_declared_searches_users_by_name_and_location(self):
        seen = []

        def stub(url, headers=None, timeout=6.0, conn=None, cache_key=None):
            seen.append(url)
            if "/search/users" in url:
                return 200, json.dumps({"items": [
                    {"login": "ali-hassan-dev"}, {"login": "alihassan99"}]}), url, ""
            if url.endswith("/users/ali-hassan-dev"):
                return 200, json.dumps({
                    "login": "ali-hassan-dev", "name": "Ali Hassan",
                    "html_url": "https://github.com/ali-hassan-dev",
                    "avatar_url": "https://avatars.example.com/ali.png",
                    "company": "@ShopSphere", "location": "Lahore, Pakistan",
                    "bio": "Backend Engineer", "email": None, "blog": ""}), url, ""
            if url.endswith("/users/alihassan99"):
                return 200, json.dumps({
                    "login": "alihassan99", "name": "Ali Hassan",
                    "html_url": "https://github.com/alihassan99",
                    "avatar_url": "", "company": None,
                    "location": "Karachi", "bio": "", "email": None,
                    "blog": ""}), url, ""
            if "/events/public" in url:
                return 200, "[]", url, ""
            return 404, "", url, ""

        github_adapter.safe_get = stub
        results = github_adapter.run(IDENTITY, {}, conn=None)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, "HIT")
        self.assertIn("location", seen[0])
        personas = results[0].personas
        self.assertEqual(personas[0]["handle"], "ali-hassan-dev")
        self.assertEqual(personas[0]["found_via"], "cross-search")
        self.assertIn("Employer: ShopSphere", personas[0]["anchor_hits"])
        self.assertEqual(personas[0]["avatar_url"],
                         "https://avatars.example.com/ali.png")

    def test_github_rate_limit_is_unchecked(self):
        github_adapter.safe_get = lambda *a, **k: (403, "", a[0], "")
        results = github_adapter.run(IDENTITY, {}, conn=None)
        self.assertEqual(results[0].status, "UNCHECKED")
        self.assertIn("rate-limited", results[0].reason)


if __name__ == "__main__":
    unittest.main()
