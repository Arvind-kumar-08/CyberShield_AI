"""Local Compose adapter: translate only known host-local service addresses."""
import os
import sys
from urllib.parse import urlsplit, urlunsplit, parse_qsl

LOCAL = {"localhost", "127.0.0.1", "::1"}

def translate(value, key):
    try:
        parsed = urlsplit(value)
        if key == "DATABASE_URL":
            schemes = {"postgresql", "postgresql+psycopg", "postgresql+psycopg2"}
            service, port, host_port = "postgres", 5432, 55433
        elif key == "REDIS_URL":
            schemes = {"redis"}
            service, port, host_port = "redis", 6379, 6380
        else:
            raise ValueError()
        if parsed.scheme not in schemes or parsed.fragment:
            raise ValueError()
        if parsed.hostname in LOCAL:
            if parsed.port != host_port:
                raise ValueError()
        elif parsed.hostname == service:
            if parsed.port not in (None, port):
                raise ValueError()
        else:
            raise ValueError()
        if any(k.lower() in {"host", "hostaddr", "port", "service", "servicefile", "unix_socket_path", "path"}
               for k, _ in parse_qsl(parsed.query, keep_blank_values=True)):
            raise ValueError()
        auth = parsed.netloc.rsplit("@", 1)[0] + "@" if "@" in parsed.netloc else ""
        return urlunsplit((parsed.scheme, auth + service + ":" + str(port),
                           parsed.path, parsed.query, ""))
    except (ValueError, TypeError):
        raise ValueError(f"{key}: expected existing local Compose endpoint and host port") from None

def prepare(environ):
    result = dict(environ)
    if result.get("APP_ENV", "").lower() not in {"local", "dev", "development"}:
        raise ValueError("APP_ENV must explicitly be local/development")
    for key in ("DATABASE_URL", "REDIS_URL"):
        result[key] = translate(result.get(key, ""), key)
    return result

def main():
    if len(sys.argv) < 2:
        sys.exit("Container command required")
    try:
        env = prepare(os.environ)
    except ValueError as exc:
        sys.exit(str(exc))
    # Replace this process. Docker init forwards signals to the real service.
    os.execvpe(sys.argv[1], sys.argv[1:], env)

if __name__ == "__main__":
    main()
