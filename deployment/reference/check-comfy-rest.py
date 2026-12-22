"""Parse the local REST extension without importing or running its code."""

import argparse
import ast
from pathlib import Path
import sys
import tokenize


def parse(path):
    with tokenize.open(path) as source:
        return ast.parse(source.read(), filename=str(path))


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("package", type=Path, help="package directory containing routes.py and executor.py")
parser.add_argument("reviewed", type=Path, help="reviewed routes.py")
args = parser.parse_args()
installed, reviewed = args.package, args.reviewed
for filename in ("routes.py", "executor.py"):
    if not (installed / filename).is_file():
        parser.error(f"REST package file missing: {installed / filename}")
installed_routes = parse(installed / "routes.py")
reviewed_routes = parse(reviewed)
if ast.dump(installed_routes) != ast.dump(reviewed_routes):
    raise SystemExit("Installed REST routes differ from the reviewed routes. Review the diff before provisioning.")

executor = parse(installed / "executor.py")
functions = {node.name: node for node in executor.body if isinstance(node, ast.AsyncFunctionDef)}
for name, keyword in (("submit_prompt", "client_id"), ("wait_for_history", "timeout")):
    fn = functions.get(name)
    if fn is None or keyword not in {arg.arg for arg in fn.args.args + fn.args.kwonlyargs}:
        raise SystemExit(f"REST executor requires async {name} with a {keyword} keyword parameter")
    if not any(isinstance(node, ast.Name) and node.id == keyword and isinstance(node.ctx, ast.Load)
               for node in ast.walk(fn)):
        raise SystemExit(f"Review {name}: {keyword} is not used")
print("REST route AST matches the review. Executor keyword contracts found.")
