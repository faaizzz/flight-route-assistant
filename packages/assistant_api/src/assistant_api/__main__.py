"""`python -m assistant_api eval` runs the behavioural evals against the configured LLM + MCP."""

import sys

from assistant_api.bootstrap import eval_main

if __name__ == "__main__":
    if sys.argv[1:] != ["eval"]:
        sys.exit("usage: python -m assistant_api eval")
    sys.exit(eval_main())
