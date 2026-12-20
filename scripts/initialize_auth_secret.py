"""Generate a local signing secret without displaying or rotating it."""
from pathlib import Path
import os
import secrets
import shutil
import subprocess

from dotenv import dotenv_values


def main() -> None:
    root = Path.cwd()
    env = root / ".env"
    if not (root / "app" / "main.py").is_file() or not env.is_file() or env.is_symlink():
        raise SystemExit("Run from project root with an existing regular .env file.")
    if any(key.upper() == "AUTH_JWT_SECRET" for key in os.environ):
        raise SystemExit("AUTH_JWT_SECRET already exists in the process environment; no change made.")
    if any(key.upper() == "AUTH_JWT_SECRET" for key in dotenv_values(env, interpolate=False)):
        print("AUTH_JWT_SECRET already exists in .env. No change made.")
        return

    git = shutil.which("git")
    if git:
        def run(*args):
            return subprocess.run([git, *args], cwd=root, capture_output=True, check=False)
        inside = run("rev-parse", "--is-inside-work-tree")
        if inside.returncode == 0 and inside.stdout.strip() == b"true":
            if run("ls-files", "--error-unmatch", "--", ".env").returncode == 0:
                raise SystemExit(".env is tracked by Git. Untrack it and review prior exposure first.")
            if run("check-ignore", "-q", "--", ".env").returncode != 0:
                raise SystemExit(".env is not ignored by Git. Add it to .gitignore first.")
        elif inside.returncode != 0:
            print("No Git worktree detected. Keep .env out of future commits.")
    else:
        print("Git not found. Keep .env out of future commits.")

    # Local, explicit one-time append. No new copy, no logging of secret.
    with env.open("ab") as handle:
        handle.write(("\nAUTH_JWT_SECRET=" + secrets.token_urlsafe(32) + "\n").encode("ascii"))
    print("AUTH_JWT_SECRET generated in .env. Do not share or commit this file.")


if __name__ == "__main__":
    main()
