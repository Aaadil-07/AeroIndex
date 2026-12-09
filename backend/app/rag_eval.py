"""
Check the knowledge base and measure retrieval quality.

Usage (run from the folder that contains the package, or adjust the module path):
  python -m aeroindex.rag_eval --lint                  # docs check only, no Ollama needed (use in CI)
  python -m aeroindex.rag_eval --lexical-only          # keyword search only, no Ollama needed
  python -m aeroindex.rag_eval                         # hybrid search, needs Ollama + embedding model
  python -m aeroindex.rag_eval --host http://localhost:11434 --embed-model nomic-embed-text -v

Run it after every docs edit and whenever you change min_score. The tuning hint at the
end shows where to put rag_min_score. Exit code is 1 if the lint or any case fails.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

try:
    from .rag import DEFAULT_MIN_SCORE, KEYWORD_MIN_SCORE, KnowledgeBase, followup_query, lint_kb
except ImportError:  # run as a plain script
    from rag import DEFAULT_MIN_SCORE, KEYWORD_MIN_SCORE, KnowledgeBase, followup_query, lint_kb


async def run(args) -> int:
    kb_dir = Path(args.kb_dir)
    failures = 0

    problems = lint_kb(kb_dir)
    if problems:
        print("DOCS LINT: problems found")
        for p in problems:
            print("  -", p)
        failures += len(problems)
    else:
        print("DOCS LINT: clean")

    if args.lint:
        return 1 if failures else 0

    if args.lexical_only:
        factory = None
    else:
        from ollama import AsyncClient
        client = AsyncClient(host=args.host)
        factory = lambda: client

    kb = KnowledgeBase(
        client_factory=factory,
        embed_model=args.embed_model,
        kb_dir=kb_dir,
        min_score=args.min_score,
    )

    cases_path = Path(args.cases) if args.cases else kb_dir / "eval_cases.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8"))

    await kb.warm_up()
    print(f"MODE: {kb.status()['mode']}  chunks={kb.status()['chunks']}  "
          f"faq={kb.status()['faq_entries']}  min_score={kb.min_score} "
          f"(keyword-only bar: {min(kb.min_score, KEYWORD_MIN_SCORE)})\n")

    pos = neg = skipped = 0
    top1 = top3 = accepted_ok = neg_ok = wrong_direct = 0
    pos_top_scores = []
    neg_top_scores = []

    for case in cases:
        q = case["q"]
        expect = case.get("expect")
        extra = followup_query(q, case.get("previous", ""))

        if args.lexical_only and case.get("needs_embeddings"):
            skipped += 1
            continue

        # "expect" may be one heading or a list of equally good headings
        acceptable = expect if isinstance(expect, list) else ([expect] if expect else [])

        raw = await kb.search(q, extra_query=extra, top_k=5, apply_threshold=False)
        accepted = [h for h in raw if kb.passes(h)]
        direct = kb.direct_answer(accepted)
        top = raw[0] if raw else None
        top_heading = top["heading"] if top else None
        top_score = top["score"] if top else 0.0

        if expect is not None:
            pos += 1
            ok1 = top_heading in acceptable
            ok3 = any(h["heading"] in acceptable for h in raw[:3])
            oka = any(h["heading"] in acceptable for h in accepted[:3])
            top1 += ok1
            top3 += ok3
            accepted_ok += oka
            if ok1:
                pos_top_scores.append(top_score)
            bad_direct = direct is not None and accepted[0]["heading"] not in acceptable
            wrong_direct += bad_direct
            passed = ok1 and oka and not bad_direct
            status = "PASS" if passed else "FAIL"
        else:
            neg += 1
            if top:
                neg_top_scores.append(top_score)
            ok = not accepted
            neg_ok += ok
            bad_direct = direct is not None
            wrong_direct += bad_direct
            passed = ok and not bad_direct
            status = "PASS" if passed else "FAIL"

        if not passed:
            failures += 1

        if args.verbose or not passed:
            exp = expect if expect is not None else "(no answer expected)"
            print(f"[{status}] {q!r}\n       expected: {exp}\n"
                  f"       top: {top_heading!r} score={top_score}"
                  f"{'  DIRECT ANSWER' if direct else ''}")

    print("\nRESULTS")
    print(f"  questions with an answer: top-1 {top1}/{pos}, top-3 {top3}/{pos}, "
          f"accepted by threshold {accepted_ok}/{pos}")
    print(f"  questions with no answer: correctly rejected {neg_ok}/{neg}")
    print(f"  wrong direct answers: {wrong_direct} (should be 0)")
    if skipped:
        print(f"  skipped (need embeddings): {skipped}")

    if pos_top_scores and neg_top_scores:
        low_pos = min(pos_top_scores)
        high_neg = max(neg_top_scores)
        print(f"\nTUNING: lowest correct top-1 score = {low_pos}, "
              f"highest no-answer score = {high_neg}")
        if low_pos > high_neg:
            print(f"  A rag_min_score between {high_neg} and {low_pos} separates them "
                  f"(try {round((low_pos + high_neg) / 2, 2)}).")
        else:
            print("  Scores overlap: improve the docs (add FAQ phrasing) or use a better "
                  "embedding model rather than moving the threshold.")

    print(f"\n{'ALL CHECKS PASSED' if not failures else str(failures) + ' problem(s)'}")
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kb-dir", default=str(Path(__file__).parent / "kb"))
    parser.add_argument("--cases", default=None, help="path to eval_cases.json (default: <kb-dir>/eval_cases.json)")
    parser.add_argument("--host", default="http://localhost:11434")
    parser.add_argument("--embed-model", default="nomic-embed-text")
    parser.add_argument("--min-score", type=float, default=0.58)
    parser.add_argument("--lexical-only", action="store_true", help="skip embeddings (no Ollama needed)")
    parser.add_argument("--lint", action="store_true", help="only check the docs")
    parser.add_argument("-v", "--verbose", action="store_true")
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
