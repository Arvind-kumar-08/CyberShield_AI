# Phase 35 — Authentication and Authorization

**Project:** CyberShield AI  
**Documentation date:** 20 December 2026 (IST)  
**Scope:** Local FastAPI authentication, PostgreSQL-backed sessions, password and token security, role-based access control, protected RAG, and end-to-end verification.

## 1. Objective and status

Phase 34 exposed the evaluated RAG pipeline through a versioned HTTP API. Anyone able to reach the previous question endpoint could invoke expensive retrieval and generation. Phase 35 adds a backend-owned identity and session boundary, without rewriting the RAG algorithms or changing the public answer/citation schema.

The goals are to:
- Register users, securely verify passwords, and issue credentials.
- Maintain multiple independent login sessions per account.
- Refresh short-lived access tokens without repeatedly asking for passwords.
- Detect consumed refresh-token reuse and revoke compromised sessions.
- Enforce logout and role changes on subsequent protected requests.
- Give both ordinary users and administrators access to the chatbot, while reserving admin-only capabilities for administrators.
- Reject unauthorized calls before expensive RAG resource acquisition.
- Give the future Flutter application and admin web portal a consistent API contract.

| Subphase | Deliverable |
|---|---|
| 35.1 | Requirements, identity/session design and API planning |
| 35.2 | SQLModel tables, constraints, indexes and Alembic migration |
| 35.3 | Argon2id password primitives and local performance benchmark |
| 35.4 | JWT access tokens, opaque refresh tokens and signing-key configuration |
| 35.5 | Registration and login |
| 35.6 | Atomic refresh-token rotation and reuse detection |
| 35.7 | Current-session logout and logout-all |
| 35.8 | Reusable authentication dependencies and RBAC |
| 35.9 | Protected RAG API, updated integration tests and authenticated benchmarks |
| 35.10 | End-to-end authentication/RAG admission verification |

**Implementation status:** code and tests were delivered for all subphases. The developer reported 19 model tests and 18 password-security tests passing, and subsequently reported successful registration/login testing. The build environment separately verified 25 token-security tests with PyJWT 2.13.0 and eight offline benchmark tests with mocked HTTP. The complete current Windows regression suite and final seven PostgreSQL-backed integration test results have not been supplied in the conversation. Thus this is implementation documentation, not a certification of a fully passed suite or production security assessment.

**Explicitly deferred:** public deployment, AWS, email verification/recovery, distributed rate limiting, browser-specific authentication, administrator provisioning and MFA, and the knowledge-base publication module. The existing evaluation snapshot remains the RAG corpus.

## 2. Authentication vs authorization

| Concept | Question | CyberShield example |
|---|---|---|
| Identification | Who is the account? | Normalized email on login |
| Authentication (AuthN) | Can the caller prove identity? | Password at login; access JWT plus live session on protected requests |
| Authorization (AuthZ) | Is that identity allowed to do this? | Only a current admin role may reach the admin-check endpoint |
| Session management | Is the login still usable? | PostgreSQL session expiry, ownership and revocation |
| Auditability | Can an operation be correlated? | Server-generated HTTP request ID, RAG request ID and safe event logging |

A valid identity does not imply permission for every action. A normal user can ask a question but cannot access the admin-only route. An expired or revoked credential cannot authenticate, regardless of the user's role.

- **401 Unauthorized**: missing, invalid or unusable authentication.
- **403 Forbidden**: authentication succeeds, but the caller lacks the required role.
- **422 Unprocessable Entity**: request violates the input contract.
- **503 Service Unavailable**: known authentication/RAG capacity or dependency issue.

Authentication must be enforced on the backend. Hiding an admin button in Flutter does not protect its API.

## 3. System architecture

```mermaid
flowchart TD
    C[Flutter / future admin client] --> M[FastAPI HTTP middleware]
    M --> R[Versioned router]
    R --> A[Auth routes]
    A --> AS[AuthService]
    AS --> P[Argon2id password security]
    AS --> T[JWT / opaque refresh primitives]
    AS --> DB[(PostgreSQL users, sessions, refresh history)]
    R --> D[CurrentUserDep]
    D --> V[JWT verification plus live DB session]
    V --> DB
    V --> OK{Authorized?}
    OK -->|No| E[Sanitized 401 / 403 / 503]
    OK -->|Admin operation| RB[AdminUserDep]
    OK -->|RAG ask| L[Acquire RAG resource lease]
    L --> CACHE[Existing Redis cache layers]
    CACHE --> PIPE[Existing retrieval and generation pipeline]
    PIPE --> MAP[Public answer and citations]
```

The authentication layer uses PostgreSQL as the authoritative store. Redis is still used by the existing RAG caches, not as an authentication-session cache or token blacklist. A refusal from authentication does not consume RAG provider quota. For accepted requests, the auth database session is closed before the RAG resource lease and model inference.

## 4. Relevant file structure

```text
CyberShield_AI/
  app/
    core/
      auth_config.py
      passwords.py
      security.py
    models/
      user.py
      auth_session.py
      refresh_token.py
      __init__.py                 # model registration
    schemas/
      auth.py                     # strict public request/response types
      rag.py                      # existing answer contract
      error.py                    # existing sanitized HTTP errors
    services/
      auth/
        auth_service.py
      rag/                        # existing RAG resources and composition
    api/
      auth_dependencies.py
      dependencies.py
      router.py
      routes/
        auth.py
        rag_routes.py
        health.py
      http_errors.py
      http_middleware.py
  alembic/
    versions/                    # auth revision b35a0201c001
  scripts/
    initialize_auth_secret.py
    benchmark_password_hashing.py
    benchmark_rag_api.py
  tests/
    test_auth_models.py
    test_password_security.py
    test_token_security.py
    test_auth_endpoints.py
    test_auth_database.py
    test_refresh_endpoint.py
    test_refresh_database.py
    test_logout_endpoints.py
    test_logout_database.py
    test_auth_access_endpoints.py
    test_auth_access_database.py
    test_rag_endpoint.py
    test_rag_api_integration.py
    test_benchmark_rag_api_auth.py
    test_auth_rag_flow_database.py
```

The separation is intentional: models describe persistence, schemas define the public contract, security modules implement cryptographic primitives, AuthService owns transactions, dependencies enforce admission, and routes expose HTTP behavior.

## 5. Database design (35.2)

```mermaid
erDiagram
    USERS ||--o{ AUTH_SESSIONS : owns
    AUTH_SESSIONS ||--o{ REFRESH_TOKENS : has_history
    USERS {
        uuid id PK
        string email UK
        string full_name
        text password_hash
        string role
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
    }
    AUTH_SESSIONS {
        uuid id PK
        uuid user_id FK
        timestamptz created_at
        timestamptz last_used_at
        timestamptz expires_at
        timestamptz revoked_at
    }
    REFRESH_TOKENS {
        uuid id PK
        uuid session_id FK
        string token_hash UK
        timestamptz created_at
        timestamptz expires_at
        timestamptz used_at
    }
```

### 5.1 Users

Each account has a UUID primary key, unique normalized email, display name, password hash, role and active flag. Database checks require nonempty fields and constrain role to `user` or `admin`. Server defaults are ordinary user and active account. Application registration never accepts caller-selected roles or account status.

UUIDs are identifiers, not secrets or an authorization mechanism. The database uniqueness constraint, rather than a preliminary lookup alone, decides duplicate registration when two transactions race.

### 5.2 Auth sessions

Each successful login has its own session. A person logging in on phone and laptop has two distinct session IDs, even though both share the same user ID. The expiry is absolute; `last_used_at` is not an idle-expiry policy. A non-null `revoked_at` invalidates the session logically.

Indexes on user ID and expiry support session management and future cleanup. User deletion is restricted while sessions exist; deleting a session cascades deletion of its refresh-token history. Logout does **not** delete these rows.

### 5.3 Refresh token history

Only the SHA-256 digest of the random refresh secret is stored. A unique digest helps identify a token. `used_at` records consumption; an unused token has a null value.

The PostgreSQL partial unique index `uq_refresh_tokens_unconsumed_session` permits at most one unconsumed refresh token per session:

```sql
CREATE UNIQUE INDEX uq_refresh_tokens_unconsumed_session
ON refresh_tokens (session_id)
WHERE used_at IS NULL;
```

This is a database invariant, not proof that a token is valid: service code must still verify the session, account and expiry. The index permits retaining consumed rows for replay detection.

**Why not store access JWTs in a table?** Their authenticity is checked cryptographically; the session ID links them to authoritative state. This reduces token storage while preserving immediate session revocation on new requests.

### 5.4 Migration

Auth migration revision `b35a0201c001` extends `acb42c6acc37`. It adds the three auth tables independently of existing documents/chunks and registers their models in `app/models/__init__.py`.

Check local migration state from the project root:

```cmd
.venv\Scripts\python.exe -m alembic current
.venv\Scripts\python.exe -m alembic heads
```

If the migration is not applied, take a local database backup and review changes before upgrading. Do not rerun a destructive downgrade to fix a test; downgrade drops authentication data.

## 6. Password security (35.3)

### 6.1 Hashing, encryption and encoding

| Mechanism | Reversible? | Typical use here |
|---|---|---|
| Base64url | Yes, no key required | Encode JWT components, random secrets |
| Encryption | Yes with appropriate key | Protect confidentiality elsewhere |
| Cryptographic hashing | No practical general inverse; guesses can be tested | Refresh-token digest |
| Password hashing / KDF | Password guesses are deliberately expensive | Argon2id password verification |

Never store a plaintext password or encrypt it merely so it can be recovered. A fast SHA-256 digest is insufficient for human-selected passwords because attackers can attempt many guesses offline. Argon2id provides adjustable memory and computation costs. OWASP recommends modern adaptive password hashing [1].

### 6.2 Actual configured policy

| Parameter | CyberShield setting |
|---|---|
| Algorithm | Argon2id, PHC representation, version 19 |
| Memory cost | 65,536 KiB = 64 MiB per new-policy operation |
| Time cost | 3 passes |
| Parallelism | 1 lane |
| Random salt | 16 bytes |
| Digest length | 32 bytes |
| New password | 15–128 normalized Unicode code points |
| Raw input bound | 512 code points before normalization |
| Normalization | NFC; no trimming, case folding or truncation |
| Legacy login | Supports valid bounded older Argon2id hashes and 1–128-character passwords |
| Compromised-password blocklist | Not implemented yet |

Format example only (not a usable credential):

```text
$argon2id$v=19$m=65536,t=3,p=1$<salt>$<digest>
```

A random per-password salt means the same password does not ordinarily produce the same encoded hash for two users. A salt is not a secret pepper; no pepper is used in this phase. Cost parameters are encoded so verification can read the original settings.

The minimum length and lack of forced composition rules are aligned with portions of NIST SP 800-63B-4 guidance [2]. This is **not** a claim of full conformity: the compromised-password blocklist, rate limiting and additional public-service controls remain incomplete.

### 6.3 Verification and rehashing

- `hash_password()`: validate, normalize, create a salted hash.
- `verify_password()`: validate the stored PHC format and bounded parameters, normalize input, verify without changing stored data.
- `verify_and_rehash_password()`: return a success boolean plus optional updated hash when current policy requires it.
- `verify_missing_user_password()`: perform dummy verification for unknown/inactive accounts; always return false.

Login does not enforce the new minimum on a valid older password. Rehashing is not password rotation: it updates stored computational parameters following successful verification. Persistence occurs only after confirming the old hash is unchanged under a user-row lock.

The format and cost bounds also prevent a corrupted stored hash from demanding arbitrarily expensive work. Accepted older hashes can have costs larger than the current creation policy; keep worker limits and rehash policy under review.

### 6.4 Timing attack mitigation and performance

Unknown users and incorrect passwords receive the same generic 401 response. Dummy verification reduces obvious CPU timing differences; it cannot guarantee identical network/database timing. Public registration currently returns duplicate email 409, which reveals account existence.

User-reported benchmark (five sequential iterations):

| Operation | Mean | Median | Max |
|---|---:|---:|---:|
| Hash | 257.68 ms | 267.56 ms | 291.80 ms |
| Verify | 243.18 ms | 239.38 ms | 288.45 ms |

These are local sequential timings, not service throughput or p95 latency. Two simultaneous operations at the configured creation cost require roughly 128 MiB for the Argon2 memory alone, plus overhead; older supported hashes may use more. More worker processes multiply independent concurrency budgets.

```cmd
.venv\Scripts\python.exe -m scripts.benchmark_password_hashing --iterations 5
```

Password work is synchronous and the sync HTTP handlers/dependencies run in FastAPI's worker thread machinery. Do not directly run expensive password hashing on an async event loop.

## 7. Access JWT and refresh token (35.4)

### 7.1 Credential comparison

| Property | Access JWT | Refresh token |
|---|---|---|
| Main purpose | Access protected APIs | Obtain a new token pair |
| Format | Signed compact JWT | Opaque random string |
| Default lifetime | Up to 15 minutes, capped by session deadline | Until absolute session expiry, unless consumed/revoked |
| Server storage | Not stored as a raw JWT | SHA-256 digest only |
| Reuse | Multiple requests until invalid | Single-use rotation |
| Revocation | Live session check | Live session and token DB checks |
| Sent to | Authorization header | Refresh endpoint JSON body |

An opaque token has no client-interpretable claims. The server generates a 256-bit random value and encodes it as 43 unpadded base64url characters. It is not a human-selected password. SHA-256 lookup is appropriate for this high-entropy token, unlike a human password hash.

### 7.2 JWT structure and signing

```text
base64url(header).base64url(payload).base64url(signature)
```

The header identifies the token type and algorithm; the payload carries claims; the signature authenticates the encoded content. HS256 is HMAC with SHA-256 and a shared server-only secret. Changing the payload without a correctly recomputed signature makes verification fail.

**Signed does not mean encrypted.** A client can read the encoded payload, so no password, email, role or private data is included. Use HTTPS for bearer credential transport [3][7].

CyberShield header:

```json
{"alg": "HS256", "typ": "cybershield-access+jwt"}
```

Claims (illustrative values, not an actual token):

| Claim | Meaning |
|---|---|
| iss | Issuer identifier |
| aud | Intended resource/API audience |
| sub | User UUID |
| sid | Auth session UUID |
| jti | Unique JWT UUID |
| iat | Issued-at UTC Unix seconds |
| nbf | Earliest accepted time, equal to iat |
| exp | Expiry UTC Unix seconds |
| token_type | access |

The decoder allows only HS256 and the expected exact header/claim set; verifies signature, issuer, audience and times; checks canonical UUIDs, integer timestamps and lifetime bounds; rejects unknown claims and token types. It does not choose an algorithm or signing key supplied by a caller. These design choices follow the direction of JWT security best practices [3].

No clock leeway is configured. Hosts need synchronized clocks. JWT NumericDate values are integer seconds; the database preserves finer timestamp precision. Access expiry is the minimum of issuance plus configured TTL and session expiry.

### 7.3 Signing configuration

Existing project dependencies: FastAPI, SQLModel, SQLAlchemy, Alembic, Pydantic and settings. Added auth-specific requirements were `pwdlib[argon2]==0.4.2`, `argon2-cffi>=23.1.0`, `PyJWT==2.15.1` (target pin) and `email-validator>=2.2,<3`. Actual installed Windows versions should be checked rather than inferred.

| Environment key | Default / expected value |
|---|---|
| AUTH_JWT_SECRET | Required; canonical base64url encoding of 32 random bytes |
| AUTH_JWT_ISSUER | cybershield-ai |
| AUTH_JWT_AUDIENCE | cybershield-api |
| AUTH_ACCESS_TOKEN_MINUTES | 15 (allowed 1–60) |
| AUTH_SESSION_DAYS | 30 (allowed 1–90) |

Use the existing initializer for a **new local environment only**, not to casually rotate the existing key:

```cmd
.venv\Scripts\python.exe -m scripts.initialize_auth_secret
```

The initializer generates a secret without printing it, refuses unsafe tracked/non-ignored .env files in a detected Git worktree, and avoids replacing an existing secret. Validate config without echoing the secret:

```cmd
.venv\Scripts\python.exe -c "from app.core.auth_config import get_auth_settings; s=get_auth_settings(); print('Auth configuration valid; access minutes:',s.access_token_minutes,'session days:',s.session_days)"
```

Settings are loaded lazily and cached per process. Restart on changes. A signing-key change invalidates old access JWTs, but does not automatically revoke opaque refresh sessions. Production key rotation and refresh-session incident policy need separate design. Never include actual keys in Git, screenshots, reports or chat.

## 8. Public API contracts

All auth endpoints are under `/api/v1/auth`. All successful auth and relevant error responses use `Cache-Control: no-store`.

| Method and path | Credential | Success | Common rejection |
|---|---|---|---|
| POST /register | Email, full_name, password | 201 PublicUser | 409 duplicate, 422 validation |
| POST /login | Email, password | 200 LoginResponse | 401 invalid credentials, 422 |
| POST /refresh | Current opaque refresh token | 200 LoginResponse | 401 invalid/expired/reused token, 422 |
| POST /logout | Bearer access JWT | 204 empty | 401 invalid session/token |
| POST /logout-all | Bearer access JWT | 204 empty | 401 invalid or revoked caller session |
| GET /me | Bearer access JWT | 200 PublicUser | 401 |
| GET /admin-check | Bearer access JWT + live admin role | 200 PublicUser | 401 or 403 |
| POST /api/v1/rag/ask | Bearer access JWT | 200 answer or abstention | 401, 422, 503 |

Known auth DB operational/pool timeout failures and busy auth slots return 503. Unexpected internal failures receive sanitized 500 responses through the existing HTTP boundary. Invalid JSON can be rejected by the framework before auth. Health endpoints and the local CLI are unchanged.

Registration example (use only synthetic credentials locally):

```json
{
  "email": "student@example.com",
  "full_name": "Test Student",
  "password": "<a-new-long-secret>"
}
```

PublicUser fields: `id`, `email`, `full_name`, `role`, `is_active`. Login/refresh return the following shape, with placeholders:

```json
{
  "user": {
    "id": "<user-uuid>",
    "email": "student@example.com",
    "full_name": "Test Student",
    "role": "user",
    "is_active": true
  },
  "access_token": "<signed-access-jwt>",
  "refresh_token": "<opaque-refresh-secret>",
  "token_type": "bearer",
  "access_expires_at": "<UTC timestamp>",
  "session_expires_at": "<UTC timestamp>"
}
```

The request schema forbids extra inputs: no client-set role, user ID, password hash, is_active, model or cache controls. Emails are normalized to lowercase ASCII after validation, supporting IDNA domains rather than SMTPUTF8 local parts; there is no email ownership or deliverability verification yet. Passwords use SecretStr and validation hides raw input in errors. Explicit response mapping is essential: repr=False does not remove fields from JSON serialization automatically.

Example error (placeholder ID):

```json
{
  "error_code": "unauthorized",
  "detail": "Authentication is required.",
  "request_id": "<server-generated-http-uuid>"
}
```

401 responses include `WWW-Authenticate: Bearer`. Auth/HTTP responses must not expose SQL errors, raw passwords, token values, hashes or provider exceptions.

## 9. Registration and login transactions (35.5)

### 9.1 Registration

1. Validate strict request; normalize email and password.
2. Compute Argon2id outside the write transaction.
3. Insert user with server-owned normal role and active flag.
4. Flush; construct the allowlisted PublicUser.
5. Commit before returning 201.
6. Map the named unique-email constraint conflict to 409 rather than expose SQL text.

### 9.2 Login

```mermaid
sequenceDiagram
    participant C as Client
    participant A as AuthService
    participant D as PostgreSQL
    C->>A: email + password
    A->>D: Read user and credential snapshot
    D-->>A: Snapshot (connection released)
    A->>A: Verify password / optional rehash
    A->>D: BEGIN, lock user row, recheck
    A->>D: Insert session and refresh digest
    A->>A: Sign JWT
    A->>D: COMMIT
    A-->>C: New access and refresh tokens
```

Why snapshot first? Hash verification is deliberately expensive. Holding a row lock during all that work would unnecessarily delay concurrent operations. After verification, the service locks the user row and rechecks active state, email and unchanged hash before issuing credentials. If credentials changed in the meantime, login is refused.

Why return after commit? Otherwise the client could receive credentials for a session which never committed. Session creation, initial refresh-token storage and optional rehash commit together.

## 10. Refresh-token rotation and replay detection (35.6)

The client presents the current opaque refresh token. No access token is required because refresh is often needed precisely when access has expired.

```mermaid
flowchart TD
    R[Receive refresh secret] --> H[Compute SHA-256 lookup digest]
    H --> L[Lock user, session, token]
    L --> Q{Account and session usable?}
    Q -->|No| N[Generic 401]
    Q -->|Yes| U{Already consumed?}
    U -->|Yes| RV[Revoke session]
    RV --> COM[Commit revocation]
    COM --> N
    U -->|No| EXP{Token and session unexpired?}
    EXP -->|No| N
    EXP -->|Yes| OLD[Set old used_at and flush]
    OLD --> NEW[Insert successor digest]
    NEW --> JWT[Sign access JWT]
    JWT --> C[Commit]
    C --> O[Return new access and refresh pair]
```

For a live session, a consumed refresh token being presented again triggers revocation. The database also checks token and session dates. The important order is **consume → flush → insert new token → commit**. Flushing first frees the partial unique-index slot. If a failure happens before commit, the transaction rolls back together.

If reuse is detected, revocation must be committed before raising InvalidCredentials. Raising inside the transaction would undo the very security change we need. The affected session is revoked, not every session of that account. Used-token history therefore cannot be erased while a live session may need replay detection.

This applies a refresh-rotation approach described by RFC 9700 [4]; CyberShield is a first-party authentication system, not a complete OAuth authorization server.

### Example timeline

| Event | Session | Refresh A | Refresh B |
|---|---|---|---|
| Login | Live | Unused | — |
| Refresh A | Live | Consumed | Unused |
| Reuse A | Revoked | Consumed | No longer usable |
| Attempt B | Remains revoked | Consumed | Rejected |

Even if the reuse was a legitimate duplicate request or a lost response retry, the server cannot distinguish it from a stolen token being replayed with certainty. The chosen policy is conservative: reauthenticate for that session.

Rotation never extends the original session expiry. Old access JWTs in the same session can remain usable until their individual expiry **unless** the session is revoked, at which point future protected requests fail.

## 11. Concurrency, transactions and database locks

A transaction provides atomicity for multi-step writes. SQLModel sessions are created and closed inside the synchronous service, not shared across threads. SQLAlchemy manages the transaction context and rollback.

For refresh/logout, the service uses PostgreSQL READ COMMITTED and a consistent lock order:

```text
User --> AuthSession --> RefreshToken (when needed)
```

`SELECT ... FOR UPDATE` locks selected rows against conflicting writes until the transaction ends [5]. Read immutable scope identifiers first, then reload/lock rows rather than relying on potentially stale loaded ORM objects. Compute the time after locks to avoid accepting credentials which expire during the wait.

| Transaction protection | Value |
|---|---|
| Refresh/logout row lock timeout | 5 seconds |
| Refresh/logout statement timeout | 10 seconds per statement |
| Authentication projection statement timeout | 5 seconds |
| Auth work limit | BoundedSemaphore(2), per process |

A partial unique index is a second line of defense for rotation; it does not replace lock ordering. Consistency matters for future password change, admin revocation and session mutation flows. Opposite lock order creates avoidable deadlock risk.

A local semaphore limits concurrent auth work across register/login/refresh/logout/authenticate in one worker. It is not an IP/user rate limiter, distributed quota or guarantee of protection against denial of service. Known DB operational or pool timeout errors are mapped to 503; not every arbitrary DB error is necessarily classified as a transient outage.

## 12. Logout and session revocation (35.7)

Logout is a server-side modification to session state, not just clearing tokens from the device.

| Operation | Scope |
|---|---|
| logout | Current verified session |
| logout-all | All currently active, unexpired sessions of the same verified account |
| Clear local tokens | Only device-side state; server revocation is not guaranteed |

Both server operations use a valid access JWT and verified ownership. The current session is marked revoked; history is retained. Repeating current logout with a still-valid JWT for that same revoked session is a safe no-op and returns 204. Logout-all with a revoked caller session returns 401: an old token must not revoke new sessions.

Example: phone session A, laptop session B. Logout A invalidates A only. Logout-all from B invalidates both remaining usable sessions for that account, but no other user's sessions. A fresh login after logout-all is allowed.

A JWT can still satisfy a signature/expiry decoder after logout. That is why subsequent routes perform a live DB check. The change is observed by requests checking after the revocation transaction commits. An already-authorized in-flight request is not forcibly canceled.

If access expiry prevents logout but refresh is still usable, the client may refresh once and then logout. If both expire, clear local credentials and require login. If the server is unreachable, clear local credentials when the user chooses logout, but don't claim the server session was revoked.

## 13. Authorization and dependency injection (35.8)

```text
HTTPBearer (no automatic framework error)
  -> get_bearer_token
  -> get_current_user
       -> get_auth_service
       -> auth_slot
       -> AuthService.authenticate
  -> CurrentUserDep
       -> require_admin
       -> AdminUserDep
```

The parser requires one usable Authorization header, the Bearer scheme, a nonempty bounded token without embedded whitespace. Authentication checks both JWT and a read-only DB projection joining the matching User and AuthSession. It returns only immutable PublicUser identity after checking account active state, permitted role, ownership, revocation, session expiry and JWT timing, including after database waits.

The admin dependency evaluates the current database role. Role is intentionally absent from JWT to avoid trusting stale permissions. No public route can grant admin status. The admin-check endpoint is a local proof, not a real admin portal.

FastAPI reuses a common dependency result within a request by default [6]. This is request-scoped reuse rather than persistent identity caching. Every newly admitted protected request checks its own credential/session. For future sensitive writes (document upload, user role mutation), authorization may need to be rechecked inside the mutation transaction, using the established lock order.

## 14. RAG integration (35.9)

The route receives `user: CurrentUserDep` and `service: RAGServiceDep`. The service dependency itself requires the same CurrentUserDep **before** it acquires the resource lease.

```python
# Conceptual excerpt
async def get_rag_service(
    request: Request,
    user: CurrentUserDep,
    payload: AskRequest,
):
    # Existing scope and resource checks follow.
    async with open_rag_service(...) as service:
        yield service
```

Explicit protection on the route also keeps auth present if a test overrides the service dependency. Both users and administrators may ask. Provider settings, candidate count, corpus selection and cache policy remain server-controlled. The response retains the prior allowlisted answer and citations.

The compatibility fix during 35.9 was important: the local `rag_routes.py` had earlier explicit 503/500 error handlers, whereas the original package assumed centralized mapping. The installer refused the modified baseline before writing project files. We checked the supplied route and dependency diff, preserved its local handlers, added auth/OpenAPI error contracts and HTTP-to-RAG ID correlation, and adjusted only the reviewed baseline. Existing safe 503/500 behavior stays intact.

**Cache boundaries:** authentication is outside the RAG cache. Cached answers do not bypass authentication. The shared caches remain suited to the evaluated public-document corpus; personalized/private corpora would need a new authorization-aware cache design, not blind reuse of this implementation. HTTP no-store is distinct from internal Redis caching.

Operational log example (fictional identifiers):

```text
rag_completed http_request_id=<http-uuid> rag_request_id=<rag-uuid> status=success
```

The HTTP middleware also logs request method, route template, status and processing duration, without submitted question text or credentials. Phase 36 will build durable request/token/latency telemetry separately; Phase 35 does not yet create dashboard analytics tables.

## 15. Future Flutter and browser client behavior

The following is a planned client contract, not implemented Flutter/web code yet.

```mermaid
flowchart TD
    A[Call protected endpoint] --> B{Response}
    B -->|200| OK[Return result]
    B -->|403| FORB[Show permission error]
    B -->|401| HAVE{Usable local refresh credential?}
    B -->|503| RET[Show temporary service issue]
    HAVE -->|No| CLEAR[Clear session and show login]
    HAVE -->|Yes| LOCK[One shared refresh operation]
    LOCK --> R{Refresh response}
    R -->|200| SAVE[Atomically replace both tokens]
    SAVE --> REPLAY[Retry eligible original request once]
    R -->|401| CLEAR
    R -->|Ambiguous failure| AMB[Do not blindly retry consumed refresh]
```

Recommended first-party Flutter integration:
- A centralized authentication provider/repository tracks session state.
- A single-flight refresh operation coordinates simultaneous 401s. Waiting callers share the result; do not start parallel rotations.
- Store refresh credentials in platform-backed secure storage. Keep access tokens in memory where practical; persist only with appropriate secure storage if necessary.
- Persist a token pair together, not one new token alongside an old one. Never log authorization headers in Dio interceptors.
- Retry the original request at most once only when it is appropriate; future mutations require idempotency and replay-safety review.
- A 403 does not mean the token expired. A 503 is not a logout signal. An ambiguous refresh failure can require re-login because reusing the old token can revoke the session.
- Keep tokens and identity coherent on logout; Flutter UI hiding admin controls is only usability, not enforcement.

The admin browser requires a separate design: prefer a server-managed or appropriately protected cookie session strategy, CSRF defense where cookies are used, HTTPS, narrow CORS policy and XSS prevention. Cookie attributes such as Secure, HttpOnly and suitable SameSite settings are building blocks, not complete protection [7]. The current JSON token response is for local testing and first-party client work; do not assume localStorage is a safe long-term store for high-value refresh tokens.

## 16. Testing strategy and results (35.10)

Testing layers answer distinct questions:

| Layer | Purpose |
|---|---|
| Primitive unit tests | Validate password policy, hash verification, JWT tampering/expiry, refresh secret format |
| Model/migration tests | Verify representation and real DB constraints, uniqueness and foreign keys |
| HTTP contract tests | Verify status codes, schemas, no-store, no leakage and dependencies with fake collaborators |
| Database integration tests | Real PostgreSQL registration, session/token transactions, replay and concurrent mutation behavior |
| RAG integration tests | Real HTTP dependency and resource lifetime; mocked provider work |
| End-to-end auth admission test | Real auth service + real DB + real routes; fake RAG factory, no LLM calls |
| Local HTTP benchmark | Measure a bounded workload; not proof of correctness or production scalability |

The following counts are the discovered test methods in the delivered suites. DB suites opt in; without opt-in, a green skipped result is not a passed DB verification. They are not a claim that all 192 tests passed on the user's machine.

| Test file | Defined cases |
|---|---:|
| test_auth_models.py | 19 (11 opt-in DB) |
| test_password_security.py | 18 |
| test_token_security.py | 25 |
| test_auth_endpoints.py | 14 |
| test_auth_database.py | 8 |
| test_refresh_endpoint.py | 9 |
| test_refresh_database.py | 10 |
| test_logout_endpoints.py | 10 |
| test_logout_database.py | 10 |
| test_auth_access_endpoints.py | 12 |
| test_auth_access_database.py | 10 |
| test_rag_endpoint.py | 21 |
| test_rag_api_integration.py | 11 |
| test_benchmark_rag_api_auth.py | 8 |
| test_auth_rag_flow_database.py | 7 |
| **Total defined in these suites** | **192** |

### Final seven scenarios

1. Register/login, reject duplicate email, verify stored password/refresh digests, current identity and RAG admission.
2. Missing, malformed, wrong-type, expired and altered-signature tokens never open the RAG lease.
3. Rotate and replay old refresh token: both access JWTs of that session become unusable; separate login session remains usable.
4. Logout rejects current session's access and refresh credentials while leaving another session valid.
5. Logout-all invalidates sessions of one user, not another user.
6. Role promotion/demotion and account deactivation are evaluated using live database state.
7. Client-supplied role and identity are rejected.

Tests generate isolated credentials, use a test signing key, run against local PostgreSQL and remove their own synthetic account/session records. Abrupt interruption can leave fixtures; use a disposable local development DB. The final suite uses a loopback-host guard and explicit environment opt-in. No public provider calls, Redis operations or embeddings are needed for this suite. Its fake response does not measure actual grounding or AI answer quality.

Local commands (Windows CMD, project root):

```cmd
.venv\Scripts\python.exe -m pip check
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_password_security.py" -v
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_token_security.py" -v
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_rag_endpoint.py" -v
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_rag_api_integration.py" -v
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_benchmark_rag_api_auth.py" -v
```

For opt-in DB verification, use an explicit local command:

```cmd
cmd /c "set CYBERSHIELD_AUTH_DB_TEST=1&&.venv\Scripts\python.exe -m unittest discover -s tests -p test_auth_rag_flow_database.py -v"
```

Expected final suite: 7 executed, no errors/failures/skips. Run the earlier DB suites similarly, replacing the file pattern with each specific suite. Do not apply this environment flag to a production database.

### Live smoke test

Start Uvicorn on loopback with configured provider/environment keys:

```cmd
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env
```

In Swagger at http://127.0.0.1:8000/docs, register a synthetic user, log in, authorize with access credential (no Bearer prefix in Swagger's dialog), then check:

| Scenario | Expected |
|---|---|
| Health live, with no token | 200 |
| Valid RAG query, no token | 401 |
| /me, valid token | 200 |
| /admin-check as normal user | 403 |
| Supported RAG question, valid token | 200, sources on success |
| Valid token + blank query | 422 |
| Logout | 204 empty |
| Reuse just-logged-out access token | 401 |

Swagger/display output contains raw tokens on login; do not paste them into logs/chats. A real RAG call can use provider quota, unlike the final mocked suite.

### Authenticated HTTP benchmark

```cmd
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode unauthorized --requests 5 --concurrency 1 --warmup 0
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode auth --requests 5 --concurrency 1 --warmup 0
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode invalid --requests 5 --concurrency 1 --warmup 0
```

Unauthorized expects 401; auth tests /me expecting 200; invalid tests authenticated 422. These cases avoid inference. A fresh access JWT is supplied through a hidden prompt (or the optional environment variable); it is not included in reports or CLI arguments. Protected modes are bounded to two concurrent requests. Readiness/auth preflights block live inference after failed checks.

Optional, quota-consuming benchmark:

```cmd
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode rag --requests 2 --concurrency 1 --delay 45 --allow-inference
```

A successful expected HTTP rejection is a valid benchmark sample, not a successful generated answer. Do not add these to answer success rates. HTTP correlation ID, wall-time and status provide useful operational measurements; semantics and retrieval quality require their separate earlier evaluation.

## 17. Security inventory and remaining production work

| Threat / failure | Implemented mitigation | Remaining considerations |
|---|---|---|
| Password DB leak | Salted Argon2id hash, bounded verification | Strong policies, compromised-password blocklist, backup/DB protection |
| Account guessing | Generic login 401/dummy hash; per-worker work limit | Distributed abuse rate limits, enumeration policy, MFA |
| JWT alteration | Fixed algorithm, signature, strict claims | TLS, signing-key rotation, clock synchronization |
| Expired/revoked session | Live authoritative account/session checks | Session cleanup, incident workflows and in-flight cancellation policy |
| Stolen refresh / reuse | Single-use rotation, transaction/partial unique index, revoke on replay | Client single-flight, secure storage, threat monitoring |
| Privilege escalation | Strict schemas, server role, live RBAC | Controlled administrator provisioning, MFA, mutation-time checks |
| Free unauthenticated AI calls | Auth gate before RAG lease | Authenticated abuse quotas, budget caps, deployment limits |
| Secrets in API/logs | Allowlisted schemas, no-store, generic errors | Logging/redaction audit, deployment and proxy security |
| Resource overload | Semaphore, DB timeouts, existing RAG lease | Distributed concurrency, rate limits, body limits, load tests |
| Browser attacks | No production browser flow yet | CSRF, secure cookies or BFF, XSS defenses and CORS |

The APP_ENV allowlist (local/dev/development/test/testing) keeps the provided auth dependency from serving in other environments. It is a development guard, not an internet-facing security boundary. Local bindings and test credentials must remain local.

Before public release, priorities are:
1. HTTPS and managed secrets, hardened environment config and backups.
2. Distributed auth/user/RAG usage limits, request-size limits and abuse detection.
3. Email ownership verification, recovery/change-password flow, compromised-password screening.
4. Admin provisioning with audited authorization and MFA; browser-specific security.
5. Session retention and cleanup that preserves live replay history.
6. Concurrency/load testing across multiple workers and full regression evidence.
7. Security review of public APIs, dependencies, logs, caches and private document isolation.

No claims of OAuth compliance, NIST conformance, penetration-test completion, or fully verified production readiness are made.

## 18. Interview revision — explain the concepts

**Why use JWT if we still query the database?** JWT proves integrity of identity/session claims and provides short-lived expiry. The DB provides revocation, active account and current role. Fully stateless validation alone would leave revoked-but-unexpired JWTs usable.

**What is the difference between access and refresh credentials?** Access credentials frequently authorize API use; refresh credentials are longer-lived, opaque and single-use to replace the pair. A refresh token is never accepted at /rag/ask.

**Why hash refresh tokens with SHA-256 but passwords with Argon2id?** Refresh secrets have cryptographically generated high entropy; passwords often do not. Argon2id makes password guesses expensive.

**Why do we keep old refresh-token rows?** To know a consumed token was presented again. Deleting the row would lose this evidence, preventing the current reuse policy.

**How do two concurrent refresh requests behave?** The first commits a rotation, the second sees the consumed token after acquiring the locks and revokes that session. Hence clients must coordinate refresh requests.

**Why not raise 401 immediately when detecting replay inside the transaction?** The transaction manager would roll back the revocation. Commit first; then return the generic error.

**What is a partial unique index?** An index enforcing uniqueness only for rows satisfying a predicate. Here, only unconsumed refresh-token rows participate, so history may remain while one active slot is enforced.

**Why release DB connections before LLM inference?** Inference can be slow and holding connections during it wastes limited pool resources and increases contention.

**Why is the client role not trusted?** Client bodies and tokens can be stale/untrusted input; the authoritative database determines current role. The backend—not UI visibility—enforces permissions.

**What if both tokens expire?** Clear local auth state and reauthenticate. If the access token alone expires and refresh is usable, perform one serialized refresh.

**What is a semaphore versus a rate limiter?** A semaphore restricts work executing at the same time; rate limiting restricts requests over time. A worker-local semaphore does not share a global limit across processes.

**How do we protect cache hits?** Auth precedes cache access; cached RAG output does not authorize a caller. Private/user-specific corpus caching requires separate scoping.

**What does a green final suite prove?** The tested real auth/database flows and protected HTTP admission behave as expected with a fake RAG factory. It cannot establish real answer quality, provider uptime, exhaustive race safety or production security.

## 19. Phase handoff

Phase 36 will introduce RAG observability: request logs, provider usage, token counts, per-stage latency, cache outcomes and failure classifications, with a durable admin-readable store. It should link HTTP and RAG request identifiers without logging raw credentials or unnecessary question content. Auth admission, user roles and the existing public response contract remain the foundation.

Later modules: admin analytics APIs, document ingestion and management, admin web portal, and Flutter client. AWS deployment is deferred until the application architecture is ready.

## 20. References

Implementation specifics in this document are based on the delivered CyberShield Phase 35 source files, readmes, local benchmark output shared by the developer, and the compatibility diff. The following authoritative resources support the general security/database concepts, not independent validation of the project:

1. [OWASP Password Storage Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) — adaptive password hashing, salts and algorithm choices.
2. [NIST SP 800-63B-4 — Authentication and Authenticator Management](https://pages.nist.gov/800-63-4/sp800-63b.html) — password length, normalization, compromised-password screening and authenticator controls.
3. [RFC 8725 — JSON Web Token Best Current Practices](https://www.rfc-editor.org/rfc/rfc8725.html) — algorithm verification, token typing and issuer/audience validation.
4. [RFC 9700 — Best Current Practice for OAuth 2.0 Security, Section 4.14.2](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14.2) — refresh credential replay detection and rotation.
5. [PostgreSQL — Explicit Locking](https://www.postgresql.org/docs/17/explicit-locking.html) — row-level locks, lock conflicts, consistent acquisition order.
6. [FastAPI — Sub-dependencies](https://fastapi.tiangolo.com/tutorial/dependencies/sub-dependencies/) — per-request dependency reuse.
7. [OWASP Session Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) — credential transport, cookies, session lifecycle and storage.
