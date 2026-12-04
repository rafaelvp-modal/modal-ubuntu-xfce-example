#!/usr/bin/env python3
"""
Set a value inside a Valve text KeyValues (.vdf) file, creating missing keys.

Usage: vdf_set.py FILE KEY/PATH/... VALUE
  e.g. vdf_set.py config.vdf "InstallConfigStore/Software/Valve/Steam/CompatToolMapping/1934680/name" GE-Proton11-14
Key matching is case-insensitive (Steam mixes "Steam" and "steam"). Edit only while Steam is stopped:
Steam rewrites these files on exit.
"""
import re
import sys


def parse(text):
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    root, stack, cur, key = {}, [], None, None
    cur = root
    for s, brace in tokens:
        if brace == "{":
            new = {}
            cur[key] = new
            stack.append(cur)
            cur, key = new, None
        elif brace == "}":
            cur = stack.pop()
        elif key is None:
            key = s
        else:
            cur[key] = s
            key = None
    return root


def dump(d, depth=0):
    out = []
    tab = "\t" * depth
    for k, v in d.items():
        if isinstance(v, dict):
            out.append(f'{tab}"{k}"\n{tab}{{\n{dump(v, depth + 1)}{tab}}}\n')
        else:
            out.append(f'{tab}"{k}"\t\t"{v}"\n')
    return "".join(out)


def main():
    path, keypath, value = sys.argv[1], sys.argv[2], sys.argv[3]
    with open(path, encoding="utf-8") as f:
        data = parse(f.read())
    cur = data
    parts = keypath.split("/")
    for p in parts[:-1]:
        match = next((k for k in cur if k.lower() == p.lower() and isinstance(cur[k], dict)), None)
        if match is None:
            cur[p] = {}
            match = p
        cur = cur[match]
    last = next((k for k in cur if k.lower() == parts[-1].lower()), parts[-1])
    cur[last] = value
    with open(path, "w", encoding="utf-8") as f:
        f.write(dump(data))
    print(f"{path}: {keypath} = {value}")


if __name__ == "__main__":
    main()
