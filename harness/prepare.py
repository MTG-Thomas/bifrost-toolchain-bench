#!/usr/bin/env python3
"""Prepare an upstream Bifrost `client/` checkout for the benchmark.

Makes the same changes as the migration proposal, generated from upstream's own
files at run time:

1. Removes `baseUrl` from tsconfig.json and tsconfig.app.json (TypeScript 7
   removed the option; `paths` is already relative, and TypeScript 5.9 accepts
   the result unchanged).
2. Fixes the three errors TypeScript 7 reports and 5.9 does not: a test mock
   missing `scrollMargin` (newer DOM library), and a redundant `?? {}` that
   TypeScript 7 reports as unreachable.
3. Builds an oxlint config with ESLint's rules: runs @oxlint/migrate on
   eslint.config.js, moves the inline `local` plugin into lint/local-rules.js
   and loads it and @shadcn/lint as oxlint JS plugins. eslint.config.js itself
   is left untouched, so ESLint runs upstream's real config.

Usage: prepare.py CLIENT_DIR OXLINT_MIGRATE_BIN
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys


def edit(path: str, old: str, new: str) -> None:
    text = open(path).read()
    if text.count(old) != 1:
        sys.exit(f"{path}: expected exactly one occurrence of {old!r}")
    open(path, "w").write(text.replace(old, new))


def main() -> None:
    client, migrate = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    os.chdir(client)

    for path in ("tsconfig.json", "tsconfig.app.json"):
        text = open(path).read()
        patched = re.sub(r'\n\t*"baseUrl": "\.",', "", text)
        if patched == text:
            sys.exit(f"{path}: no baseUrl to remove")
        open(path, "w").write(patched)
    edit("src/components/tables/DocumentInspector.tsx",
         "return ((document?.data ?? {}) as Record<string, unknown>) ?? {};",
         "return (document?.data ?? {}) as Record<string, unknown>;")
    edit("src/components/ui/infinite-scroll-sentinel.test.tsx",
         '\trootMargin = "";\n', '\trootMargin = "";\n\tscrollMargin = "";\n')

    config = open("eslint.config.js").read()
    start = config.index("function staticClassString")
    end = config.index("export default tseslint.config(")
    body = config[start:end].rstrip()
    if not body.endswith("};"):
        sys.exit("eslint.config.js: unexpected shape of the local plugin")
    body = body.replace("export const local = {", 'export const local = {\n\tmeta: { name: "local" },', 1)
    os.makedirs("lint", exist_ok=True)
    open("lint/local-rules.js", "w").write(
        "/* Local design-governance rules (moved verbatim from eslint.config.js). */\n" + body + "\n\nexport default local;\n")
    open("lint/shadcn.js", "w").write('export { plugin as default } from "@shadcn/lint";\n')
    local_rules = re.findall(r'"local/([a-z-]+)": "error"', config)
    note = re.search(r'shadcn: \{\s*note:\s*"([^"]*)"', config).group(1)

    subprocess.run(["node", migrate, "eslint.config.js", "--output-file", ".oxlintrc.migrated.json"], check=True)
    oxc = json.load(open(".oxlintrc.migrated.json"))
    for override in oxc["overrides"]:
        override.pop("jsPlugins", None)
    rules = oxc["overrides"][0]["rules"]
    for name in local_rules:
        rules[f"local/{name}"] = "error"
    oxc.pop("$schema", None)
    oxc["jsPlugins"] = [{"name": "shadcn", "specifier": "./lint/shadcn.js"},
                        {"name": "local", "specifier": "./lint/local-rules.js"}]
    oxc["settings"] = {"shadcn": {"note": note}}
    json.dump(oxc, open(".oxlintrc.json", "w"), indent=1)

    native = json.loads(json.dumps(oxc))
    native.pop("jsPlugins")
    native.pop("settings")
    for override in native["overrides"]:
        override["rules"] = {k: v for k, v in override["rules"].items() if not k.startswith(("shadcn/", "local/"))}
    native["overrides"] = [o for o in native["overrides"] if o["rules"]]
    json.dump(native, open(".oxlintrc.native.json", "w"), indent=1)
    os.remove(".oxlintrc.migrated.json")
    print(f"prepared {client}: {len(rules)} rules in the main override, local rules {local_rules}")


if __name__ == "__main__":
    main()
