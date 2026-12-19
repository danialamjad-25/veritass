"""Evaluation harness: FAR, Precision@1, Hit@5, MRR, 4-stage ablation.
Runs the real scoring / clustering / contradiction functions against
data/eval_sample.json (12 labeled synthetic cases)."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.engine.scoring import score_persona, verdict_for
from app.engine.clustering import cluster_personas
from app.engine.contradictions import check_timeline


def evaluate(cases, stage):
    rows = []
    for case in cases:
        identity = case["identity"]
        personas = []
        for idx, raw in enumerate(case["personas"]):
            p = dict(raw)
            p["id"] = idx + 1
            p["score"] = score_persona(identity, p, stage=stage)
            personas.append(p)
        clustered = cluster_personas(personas)
        ranked_ids = []
        for cluster in clustered["clusters"]:
            for member in cluster["members"]:
                ranked_ids.append(member["id"])
        # any persona dropped into ambiguous still counts at the tail
        for p in personas:
            if p["id"] not in ranked_ids:
                ranked_ids.append(p["id"])
        truth = case["true_persona_id"]
        rank = ranked_ids.index(truth) + 1 if truth in ranked_ids else 99
        top = personas[ranked_ids[0] - 1] if ranked_ids else None
        top_verdict = verdict_for(top["score"]["bits"],
                                  top["score"]["independent_source_groups"],
                                  top["score"]["hard_flags"]) if top else "UNCHECKED"
        contradictions = check_timeline(identity)
        rows.append({"id": case["id"], "group": case["group"], "rank": rank,
                     "top_id": ranked_ids[0] if ranked_ids else None,
                     "truth": truth, "top_verdict": top_verdict,
                     "contradictions": len([c for c in contradictions
                                             if c["severity"] == "CONTRADICTION"])})
    return rows


def metrics(rows):
    n = len(rows)
    p_at_1 = sum(1 for r in rows if r["rank"] == 1) / n
    hit5 = sum(1 for r in rows if r["rank"] <= 5) / n
    mrr = sum(1.0 / r["rank"] if r["rank"] < 99 else 0 for r in rows) / n
    corroborated = [r for r in rows if r["top_verdict"] == "CORROBORATED"]
    far = (sum(1 for r in corroborated if r["top_id"] != r["truth"]) / len(corroborated)
           if corroborated else 0.0)
    return {"P@1": p_at_1, "Hit@5": hit5, "MRR": mrr, "FAR@CORROBORATED": far,
            "corroborated_count": len(corroborated)}


def main():
    data = json.loads((Path(__file__).resolve().parent.parent / "data" / "eval_sample.json")
                      .read_text(encoding="utf-8"))
    cases = data["cases"]
    print("VERITAS EVALUATION — 12 labeled synthetic cases")
    print("=" * 78)
    stage_names = {1: "(a) Name-only", 2: "(b) + Rare anchors",
                   3: "(c) + Negative penalties & cannot-link",
                   4: "(d) + Photo pHash & 1-hop pivot"}
    final_rows = None
    for stage in (1, 2, 3, 4):
        rows = evaluate(cases, stage)
        m = metrics(rows)
        print(f"{stage_names[stage]:<44} P@1={m['P@1']:.3f}  Hit@5={m['Hit@5']:.3f}  "
              f"MRR={m['MRR']:.3f}  FAR={m['FAR@CORROBORATED']:.3f} "
              f"(corroborated={m['corroborated_count']})")
        final_rows = rows
    print("-" * 78)
    for group in ("unique", "common", "sparse", "contradiction"):
        rows = [r for r in final_rows if r["group"] == group]
        if rows:
            m = metrics(rows)
            print(f"Group {group:<15} n={len(rows)}  P@1={m['P@1']:.3f}  "
                  f"Hit@5={m['Hit@5']:.3f}  MRR={m['MRR']:.3f}")
    print("-" * 78)
    for r in final_rows:
        mark = "OK " if r["rank"] == 1 else "MISS"
        print(f"[{mark}] {r['id']:<28} group={r['group']:<14} true-rank={r['rank']} "
              f"top-verdict={r['top_verdict']:<14} timeline-contradictions={r['contradictions']}")
    m = metrics(final_rows)
    print("=" * 78)
    print(f"FINAL  False Attribution Rate @CORROBORATED = {m['FAR@CORROBORATED']:.3f} · "
          f"Precision@1 = {m['P@1']:.3f} · Hit@5 = {m['Hit@5']:.3f} · MRR = {m['MRR']:.3f}")


if __name__ == "__main__":
    main()
