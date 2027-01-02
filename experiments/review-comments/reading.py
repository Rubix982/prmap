"""The comments as plain text for a reader.   python reading.py OUT.json READING.txt"""
import json
import re
import sys


def clean(t: str) -> str:
    t = re.sub(r"<!--.*?-->|<details>.*?</details>", " ", t, flags=re.S)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)|<(?:/?(?:sub|sup|br|a|img|picture|source|p|div|h\d|b|i|details|summary)\b)[^>]*>", " ", t)
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]+", " ", t)).strip()


with open(sys.argv[2], "w") as f:
    for c in json.load(open(sys.argv[1])):
        f.write(f"\n##### {c['id']} | {c['language']} | {c['path']}:{c['line']}\nPR: {c['title'][:120]}\n{clean(c['body'])[:1500]}\n--- code\n"
                + "\n".join(x[:200] for x in c["hunk"].split("\n")[-16:]) + "\n")
