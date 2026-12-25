"""Explicit opt-in standalone live rewrite; no retrieval, database or answer generation."""
import argparse
import asyncio
from dotenv import load_dotenv

from app.services.query_rewriting.query_rewriter import RewriteSettings, open_query_rewriter


async def run(args):
    settings = RewriteSettings(mode=args.mode)
    try:
        async with open_query_rewriter(settings) as rewriter:
            result = await rewriter.rewrite(args.query)
    except Exception as exc:
        print("Could not initialize rewriter:", type(exc).__name__)
        return 1
    # The user explicitly supplied this query; never print secrets/provider exception details.
    print(result.model_dump_json(indent=2))
    return 1 if result.status == "fallback" else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--query", required=True)
    p.add_argument("--mode", choices=("off", "conditional", "always"), default="conditional")
    p.add_argument("--allow-model-calls", action="store_true")
    a = p.parse_args()
    if a.mode != "off" and not a.allow_model_calls:
        p.error("Explicit --allow-model-calls required; use only synthetic questions")
    load_dotenv()
    return asyncio.run(run(a))


if __name__ == "__main__":
    raise SystemExit(main())
