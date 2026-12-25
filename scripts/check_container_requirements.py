"""Fail early on obvious non-portable or unsafe dependency references.

Only plain PEP 508 package specifications are accepted. Never print the
requirements text, URL, or credentials. This is not a Linux wheel resolver.
"""
from pathlib import Path
import argparse
import re
import sys

try:
    from packaging.requirements import Requirement, InvalidRequirement
    from packaging.utils import canonicalize_name
except ImportError:
    from pip._vendor.packaging.requirements import Requirement, InvalidRequirement
    from pip._vendor.packaging.utils import canonicalize_name

WINDOWS_ONLY = {"pywin32", "pypiwin32", "pywinpty", "windows-curses", "wmi", "pyreadline3"}

def audit(text):
    errors, warnings, count = [], [], 0
    for number, raw in enumerate(text.splitlines(), 1):
        line = re.split(r"\s+#", raw.strip(), maxsplit=1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-") or re.search(r"(?:https?://|git\+|file:|\\\\|[A-Za-z]:\\)", line, re.I):
            errors.append(f"Line {number}: unsupported directive, URL, or local path; review locally.")
            continue
        try:
            req = Requirement(line)
        except InvalidRequirement:
            errors.append(f"Line {number}: not a plain PEP 508 requirement; review locally.")
            continue
        if req.url:
            errors.append(f"Line {number}: direct URL dependency is not supported by this build.")
            continue
        count += 1
        name = canonicalize_name(req.name)
        environment = {"os_name":"posix","sys_platform":"linux","platform_system":"Linux",
                       "platform_machine":"x86_64","platform_python_implementation":"CPython",
                       "implementation_name":"cpython","python_version":"3.12",
                       "python_full_version":"3.12.9","implementation_version":"3.12.9"}
        applies = req.marker is None or req.marker.evaluate(environment=environment)
        if applies and name in WINDOWS_ONLY:
            errors.append(f"Line {number}: {name} applies on Linux; inspect necessity and platform marker.")
        if applies and not any(s.operator in {"==","==="} and "*" not in s.version for s in req.specifier):
            warnings.append(f"Line {number}: {name} has no exact version pin.")
    if not count:
        errors.append("No package requirements identified.")
    return count, errors, warnings

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path",nargs="?",default="requirements.txt",type=Path)
    args=parser.parse_args()
    try:
        count, errors, warnings=audit(args.path.read_text(encoding="utf-8-sig"))
    except (OSError,UnicodeError):
        parser.exit(1,"Could not read requirements file.\n")
    print(f"Parsed package requirements: {count}")
    for w in warnings: print("[WARN]",w)
    for e in errors: print("[BLOCK]",e)
    if errors:
        parser.exit(1,"Container dependency preflight blocked. No dependencies modified.\n")
    print("CONTAINER DEPENDENCY PREFLIGHT PASSED")
    print("Linux wheel availability and native libraries must still be verified by the Docker build.")

if __name__=="__main__":
    main()
