"""Check import spelling against Git and public imports against a packed npm archive."""
import json
import os
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

IMPORT = re.compile(r"""(?:^\s*(?:import|export)\s+(?:[^;'"]*?\sfrom\s*)?|\b(?:import|require)\(\s*)['"](\.{1,2}/[^'"]+)['"]""", re.MULTILINE)
EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".json")


def tracked_paths(root):
    try:
        result = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "."],
                                check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        return {}
    paths = result.stdout.decode("utf8", errors="surrogateescape").split("\0")
    index = {}
    for path in filter(None, paths):
        index.setdefault(path.casefold(), set()).add(path)
    return index


def check_case(path, text, root, index):
    parent = path.parent.relative_to(root).as_posix()
    for match in IMPORT.finditer(text):
        spec = match.group(1)
        target = posixpath.normpath(posixpath.join(parent, spec))
        suffixes = [""] + list(EXTENSIONS) + ["/index" + ext for ext in EXTENSIONS]
        candidates = [target + suffix for suffix in suffixes]
        if any(c in index.get(c.casefold(), ()) for c in candidates):
            continue
        for candidate in candidates:
            matches = index.get(candidate.casefold(), ())
            if len(matches) == 1:
                actual = next(iter(matches))
                yield text.count("\n", 0, match.start(1)) + 1, f"{spec} differs in case from Git path {actual}"
                break


def check_archive(archive, imports):
    """Install a local archive into a temporary consumer and resolve ESM entry points."""
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise ValueError("npm is required")
    with tarfile.open(archive, "r:gz") as tar:
        manifest = json.load(tar.extractfile("package/package.json"))
    name = manifest["name"]
    if any(spec != name and not spec.startswith(name + "/") for spec in imports):
        raise ValueError(f"Every import must belong to {name}")
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "package.json").write_text('{"private":true}', encoding="utf8")
        shutil.copyfile(archive, Path(tmp, "candidate.tgz"))
        subprocess.run([npm, "install", "--ignore-scripts", "--no-audit", "--no-fund", "--",
                        "./candidate.tgz"], cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        script = """
import { statSync } from 'node:fs';
for (const spec of process.argv.slice(1)) {
  try {
    const url = new URL(import.meta.resolve(spec));
    if (!statSync(url).isFile()) throw new Error('Expected a file');
    console.log('OK', spec);
  } catch (error) {
    console.error(spec, error.message);
    process.exitCode = 1;
  }
}
"""
        return subprocess.run(["node", "--input-type=module", "-e", script, "--", *imports], cwd=tmp).returncode
