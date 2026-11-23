"""Parse one document in its own process, so runner.py can stop it if a malformed file hangs it.

Takes the file type as an argument and the document on stdin, and writes the result as JSON on
stdout. JSON rather than pickle, because this process handles untrusted files and pickle would let
a compromised parser run code in the parent.
"""

import json
import sys
from dataclasses import asdict

from irisk_context_rag.parsing.base import ParseError
from irisk_context_rag.parsing.registry import parser_for


def main() -> int:
    file_type = sys.argv[1]
    content = sys.stdin.buffer.read()
    result_stream = sys.stdout.buffer
    sys.stdout = sys.stderr  # Anything a library prints must not corrupt the result.
    try:
        output = parser_for(file_type).parse(content)
        result = {
            "blocks": [asdict(block) for block in output.blocks],
            "warnings": list(output.warnings),
        }
    except ParseError as error:
        result = {"error": str(error)}
    # Includes running out of memory or recursion on a malformed file. The message isn't used,
    # because it could quote document content.
    except Exception:
        result = {"error": f"can't be read as a {file_type} file"}
    result_stream.write(json.dumps(result).encode("ascii"))
    result_stream.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
