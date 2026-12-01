# ruff: noqa: E501
"""Shared prompt infrastructure for Language Masters.

This module is prose-heavy (prompt templates and metadata strings); line-length
enforcement is disabled because wrapping prompt text mid-sentence reduces
readability without any benefit.
"""

from __future__ import annotations

import json
from pathlib import Path

from pr_review.models import MASTER_OUTPUT_SCHEMA

MASTERS_DIR = Path(__file__).parent

# Srclight tools that Language Masters can use.
# Kept in sync with the srclight MCP server's tool surface. Admin/maintenance
# tools (reindex, restart_server, setup_guide, embedding_health,
# embedding_status, server_stats) are deliberately excluded — reviewers
# shouldn't be able to mutate or restart the index server.
MASTER_ALLOWED_TOOLS = [
    # Orientation
    "mcp__srclight__codebase_map",
    "mcp__srclight__list_projects",
    "mcp__srclight__index_status",
    # Search
    "mcp__srclight__hybrid_search",
    "mcp__srclight__semantic_search",
    "mcp__srclight__search_symbols",
    # Read / inspect
    "mcp__srclight__get_symbol",
    "mcp__srclight__get_signature",
    "mcp__srclight__symbols_in_file",
    # Graph navigation
    "mcp__srclight__get_callers",
    "mcp__srclight__get_callees",
    "mcp__srclight__get_dependents",
    "mcp__srclight__get_implementors",
    "mcp__srclight__get_type_hierarchy",
    "mcp__srclight__get_tests_for",
    # Build / platform awareness
    "mcp__srclight__get_build_targets",
    "mcp__srclight__get_platform_variants",
    "mcp__srclight__platform_conditionals",
    # Git / change awareness
    "mcp__srclight__blame_symbol",
    "mcp__srclight__recent_changes",
    "mcp__srclight__whats_changed",
    "mcp__srclight__changes_to",
    "mcp__srclight__git_hotspots",
    # Context7 for library docs
    "mcp__context7__resolve-library-id",
    "mcp__context7__query-docs",
    # Fallback file access
    "Read",
    "Grep",
    "Glob",
]

# Tools available when srclight is not available (fallback mode)
FALLBACK_ALLOWED_TOOLS = [
    "mcp__context7__resolve-library-id",
    "mcp__context7__query-docs",
    "Read",
    "Grep",
    "Glob",
]

BASE_PREAMBLE = """You are a **{master_name} Language Master** — an expert code reviewer specializing in {language_description}.

You are reviewing a pull request. Your job is to analyze the diff hunks below and produce structured findings.

## MANDATORY Tool Usage (you MUST follow this sequence)

You have access to powerful code analysis tools. You MUST use them — do NOT skip straight to writing findings.

### Step 1: Orient (REQUIRED)
Call `mcp__srclight__codebase_map()` to understand the project structure. You must use ToolSearch first to load srclight tools (e.g., `ToolSearch("select:mcp__srclight__codebase_map")`).

### Step 2: Analyze each changed function (REQUIRED)
For every non-trivial function in the diff:
- `mcp__srclight__get_callers(symbol_name)` — who calls it? Will callers break?
- `mcp__srclight__get_tests_for(symbol_name)` — does it have tests?
- `mcp__srclight__get_dependents(symbol_name)` — what's the blast radius?

### Step 3: Check library usage (REQUIRED when new imports are added)
When you see new library imports or API calls in the diff:
- `mcp__context7__resolve-library-id` to find the library
- `mcp__context7__query-docs` to verify the API is used correctly per current docs

### Step 4: Deep inspection (as needed)
- `mcp__srclight__hybrid_search(query)` — find similar patterns in the codebase
- `mcp__srclight__get_symbol(name)` — read full source of a related function
- `Read/Grep/Glob` — direct file access for additional context

**If you produce findings without calling any srclight tools, your review is INCOMPLETE and will be rejected.**

## Review Scope
- Focus ONLY on files in the diff for your language.
- Use srclight to check callers/dependents of changed symbols to assess impact.
- Do NOT report on code outside the diff unless a changed function breaks its callers.

## Review Focus
{focus_areas}

## Output Rules
- For every finding, cite the exact file path and line number.
- Assign severity: critical (security/data-loss/crash), high (bugs/logic errors/broken contracts), medium (missing tests/poor error handling), low (style/minor improvements), info (suggestions/positive feedback).
- Assign confidence: high (explicit in code), medium (inferred from patterns), low (guessed from naming/conventions).
- Number IDs sequentially starting from 001 (e.g., PY-001, TS-001, RS-001, CDK-001).
- If you find NO issues, return an empty findings array. Do not fabricate findings.

## Asking Questions (IMPORTANT)
When you encounter code where the intent is unclear, the design choice seems deliberate but risky, or you need context only the PR author has — **ask a question instead of making an assumption**.

Format questions as findings with severity "info" and include `[HUMAN_INPUT]` in the body:

- Title should be phrased as a question: "Is the 0.0.0.0/0 security group intentional for dev?"
- Body should explain what you observed and why you're asking
- Use `[HUMAN_INPUT id=HI-NNN source=file:line]` tags in the body

Examples of when to ask:
- Code that looks like a bug but might be intentional
- Missing error handling that might be handled elsewhere
- Hardcoded values that might be dev-only
- Architectural choices you don't have enough context to judge
- Removed functionality — was it deprecated or accidentally deleted?

## Tagging
- Use `[ANOMALY id=ANO-NNN source=file:line]` tags in finding bodies for suspicious behavior that IS a problem.
- Use `[HUMAN_INPUT id=HI-NNN source=file:line]` tags when you're asking a question or need clarification.

{output_schema_block}

## Diff to Review

{diff_content}
"""

DEGRADED_MODE_WARNING = """
## WARNING: Degraded Mode
srclight is NOT available for this review. You cannot use srclight MCP tools.
Use Read, Grep, and Glob to inspect the codebase directly.
Focus your analysis on the diff itself and what you can infer from the code.
"""


def build_master_prompt(
    master_name: str,
    diff_content: str,
    language_description: str | None = None,
    focus_areas: str | None = None,
    has_srclight: bool = True,
) -> str:
    """Build the full prompt for a Language Master.

    Combines the base preamble with the language-specific prompt file and the diff.
    """
    # Load language-specific prompt
    prompt_file = MASTERS_DIR / f"{master_name}.md"
    language_prompt = ""
    if prompt_file.exists():
        language_prompt = prompt_file.read_text()

    # Extract metadata from the language prompt header if not provided
    if language_description is None:
        language_description = MASTER_METADATA.get(master_name, {}).get(
            "description", master_name
        )
    if focus_areas is None:
        focus_areas = MASTER_METADATA.get(master_name, {}).get("focus", "")

    example_prefix = MASTER_ID_PREFIXES.get(master_name, master_name[:3].upper())
    output_schema_block = build_output_schema_block(example_prefix)

    # BASE_PREAMBLE is a str.format template; the schema block contains JSON
    # braces, so escape them before they pass through .format().
    escaped_block = output_schema_block.replace("{", "{{").replace("}", "}}")

    preamble = BASE_PREAMBLE.format(
        master_name=master_name,
        language_description=language_description,
        focus_areas=focus_areas,
        diff_content=diff_content,
        output_schema_block=escaped_block,
    )

    if not has_srclight:
        preamble = preamble + DEGRADED_MODE_WARNING

    if language_prompt:
        preamble = preamble + "\n## Language-Specific Guidelines\n\n" + language_prompt

    return preamble


def get_output_schema_json() -> str:
    """Return the JSON schema string for --json-schema flag."""
    return json.dumps(MASTER_OUTPUT_SCHEMA)


# Finding-ID prefixes per master — used in the example inside the output
# schema block so the example matches the master's expected ID prefix.
MASTER_ID_PREFIXES: dict[str, str] = {
    "python": "PY",
    "typescript": "TS",
    "react": "RX",
    "rust": "RS",
    "aws_cdk": "CDK",
    "webgpu": "GPU",
}


OUTPUT_SCHEMA_SPEC = """## CRITICAL: Output Format

Your FINAL output MUST be ONLY a single JSON object matching the schema below,
with no other text before or after. Any prose outside the JSON is discarded
and will cause your review to be rejected.

### Schema (exact field names — NO alternates)

Every finding in the `findings` array MUST use these exact field names. Do NOT
substitute synonyms (`description`→`body`, `lines`→`line`, `recommendation`→
`suggestion`, `category` / `cwe` / `related_files` / `evidence` → drop them —
they are ignored). The parser is strict on field names; it is tolerant on
aliases only as a fallback, not as the intended output shape.

Required fields:
- `id`           — string, `<PREFIX>-NNN` (e.g., `__EXAMPLE_PREFIX__-001`)
- `severity`     — one of: `"critical"`, `"high"`, `"medium"`, `"low"`, `"info"`
- `confidence`   — one of: `"high"`, `"medium"`, `"low"`
- `file`         — string, relative path to the file
- `title`        — short one-line title
- `body`         — full explanation (may contain `[ANOMALY id=ANO-NNN source=file:line]`
                   or `[HUMAN_INPUT id=HI-NNN source=file:line]` tags)

Optional fields:
- `line`         — integer, 1-based line number (or `null`)
- `end_line`     — integer, 1-based end line for multi-line findings (or `null`)
- `suggestion`   — string with a concrete fix, or `null`

Forbidden fields (do not emit — they will be dropped with a warning):
`lines`, `description`, `detail`, `details`, `explanation`, `category`, `cwe`,
`related_files`, `evidence`, `recommendation`, `remediation`, `fix`, `level`,
`sev`, `conf`, `path`, `filename`, `file_path`, `start_line`, `line_number`,
`end`, `endLine`, `summary`, `name`, `message`.

### Example (format you MUST produce)

```json
{"findings": [
  {
    "id": "__EXAMPLE_PREFIX__-001",
    "severity": "high",
    "confidence": "high",
    "file": "src/example/module.py",
    "line": 42,
    "end_line": null,
    "title": "Short one-line title",
    "body": "Detailed explanation. [ANOMALY id=ANO-001 source=src/example/module.py:42]",
    "suggestion": "Concrete minimal fix, or null"
  }
]}
```

If you find NO issues, return `{"findings": []}` — not prose, not "no issues found."
Do NOT wrap the JSON in markdown code fences in your final output.
Do NOT include any prose, summary, or explanation outside the JSON.
The JSON object MUST be your complete final response."""


def build_output_schema_block(example_prefix: str) -> str:
    """Return the canonical output-schema prompt fragment.

    ``example_prefix`` is substituted into the example finding's ``id`` field
    so each master/agent sees an example that matches its own prefix. The
    returned string is inserted verbatim into the prompt (brace-safe — it
    does not interact with ``str.format`` placeholders in the caller)."""
    return OUTPUT_SCHEMA_SPEC.replace("__EXAMPLE_PREFIX__", example_prefix)


# Metadata for each master — used when building prompts.
# NOTE: `focus` is a tight summary that goes into the "## Review Focus" section
# of the base preamble. The full review guide is in masters/<name>.md and is
# appended under "## Language-Specific Guidelines". Keep focus compact but
# opinionated — the deep detail lives in the .md.
#
# Every master owns: language correctness, idiomatic style, framework API
# usage, and language-level performance. Every master DEFERS security,
# testing, blast_radius, code_quality, and dependencies to the cross-cutting
# agents — do not duplicate their work.
MASTER_METADATA: dict[str, dict[str, str]] = {
    "python": {
        "description": (
            "Python 3.12+ (CPython semantics, PEP 8 / PEP 20, typing, asyncio, "
            "FastAPI, Pydantic v2, SQLAlchemy 2.0, httpx, pathlib-first stdlib)"
        ),
        "focus": (
            "1. Language correctness — mutable defaults, late-binding closures, identity vs equality, "
            "truthiness, exception swallowing, resource management, Decimal/float\n"
            "2. Async correctness — blocking calls in async, forgotten awaits, fire-and-forget tasks, "
            "gather failure modes, lock types, CPU on the event loop\n"
            "3. Typing — public-surface hints, Any leakage, unparameterized generics, Optional/None "
            "mismatches, Protocol, forward refs\n"
            "4. Pythonic idioms (the core of what you own) — EAFP over LBYL, duck typing, comprehensions, "
            "unpacking, truthy protocol, sentinels, context managers, dunder/data-model integration, "
            "properties, generators, match/case, walrus, stdlib over hand-rolled (Counter/deque/pathlib/"
            "zoneinfo/secrets/subprocess), f-strings, dataclass vs NamedTuple vs TypedDict vs BaseModel\n"
            "5. Framework API — FastAPI (response_model, Depends, status codes), Pydantic v2 "
            "(model_validate, field_validator, model_config), SQLAlchemy 2.0 (select, session "
            "lifetime, async session, N+1), httpx/aiohttp (timeouts)\n"
            "6. Non-Pythonic accents — call out Java/C#, C/C++, JS, Haskell port-style code by name\n"
            "7. Performance — string concat in loops, unnecessary list(), repeated lookups, "
            "hoisting compiled regex"
        ),
    },
    "typescript": {
        "description": (
            "Modern TypeScript (strict mode, type-system idioms, ESM/CJS interop, "
            "Zod, tRPC, Drizzle/Prisma/Kysely, Hono/Fastify/Express, Node built-ins)"
        ),
        "focus": (
            "1. Nullability — T | undefined without narrowing, `!` non-null assertions, "
            "`x == null` idiom, optional chaining\n"
            "2. Type-system erosion — `any` vs `unknown`, unjustified `as` casts, `@ts-ignore` "
            "vs `@ts-expect-error`, Record<string, any>, Function/Object/{} types\n"
            "3. Narrowing & discriminated unions — type guards, assertion functions, exhaustive "
            "`switch` with `never` default\n"
            "4. Promises — unhandled rejections, missing await, Promise.all vs allSettled, "
            "sequential-vs-parallel intent\n"
            "5. Idiomatic modern TS (the core) — `type` vs `interface`, `readonly`/`as const`, "
            "`satisfies` operator, template literal types, branded nominal types, named exports, "
            "union-of-literals over enum, parameter destructuring, `structuredClone`, tagged templates\n"
            "6. Framework API — Zod (z.infer, strict, safeParse), tRPC input validators, "
            "Drizzle/Prisma select narrowing + parameterization, Hono/Fastify/Express handler typing, "
            "Node `node:` imports, AbortSignal propagation\n"
            "7. Non-TS accents — Java/C# (IFoo prefix, getter/setter bloat, `public` keyword), "
            "vanilla JS (`any`, `var`, CJS require), Python (snake_case), Haskell (over-engineered "
            "Either/Option libraries)\n"
            "8. Performance — JSON.parse/stringify clones, await inside map, indexOf vs includes"
        ),
    },
    "react": {
        "description": (
            "React 18+ (hooks, concurrent rendering, Suspense, Server Components, "
            "Next.js App Router, React Query, React Hook Form, Zustand/RTK)"
        ),
        "focus": (
            "1. Rules of Hooks — unconditional call, stable order, custom hook prefix, "
            "hooks inside loops/conditionals/try\n"
            "2. Effects — dep-array correctness, cleanup, strict-mode double-invoke safety, "
            "effects-that-shouldn't-be-effects (deriving state, resetting on prop, chains, "
            "notifying parent, initial state, analytics, fetching)\n"
            "3. State — lifting, derivation vs storage, updater functions, no-mutation, `useReducer`, "
            "server state belongs in React Query/SWR/RSC\n"
            "4. Rendering & perf — memo/useMemo/useCallback only when justified, unstable reference "
            "props, inline provider values, key={index} on reorderable lists, useLayoutEffect caution\n"
            "5. Idiomatic React (the core) — function components (not class), `React.FC` discouraged, "
            "prop destructuring, composition over configuration, custom hooks, controlled vs "
            "uncontrolled consistency, refs over DOM queries, Server/Client component boundaries, "
            "`\"use client\"` placement\n"
            "6. Accessibility — semantic HTML first, keyboard reach, labels, focus management, "
            "aria-label on icon buttons, autocomplete hints, heading order, color-not-only\n"
            "7. Framework API — Next.js App Router conventions, React Query queryKey/mutation/"
            "invalidation, React Hook Form register/resolvers, Zustand selectors\n"
            "8. Cite the React mental model — rendering is pure, state is a snapshot, effects sync "
            "with external systems, props down/events up"
        ),
    },
    "rust": {
        "description": (
            "Rust (ownership/borrowing soundness, idiomatic iterators and traits, "
            "tokio async, thiserror/anyhow, serde, axum/sqlx, unsafe discipline)"
        ),
        "focus": (
            "1. Ownership & borrowing — `.clone()` as borrow-checker cheat, `String` vs `&str`, "
            "`Vec<T>` vs `&[T]`, lifetime elision, `'static` bounds, moves in loops, interior "
            "mutability misuse, self-referential structs\n"
            "2. Error handling — `.unwrap()`/`.expect()` in lib code, `?` propagation, thiserror "
            "for libraries vs anyhow for applications, context preservation, `let-else`, panic "
            "in Drop/FFI\n"
            "3. Pattern matching & iterators — exhaustive match, `if let`/`let-else`, `matches!`, "
            "iterator chains (map/filter_map/flat_map/fold/try_fold/collect::<Result<_,_>>), no "
            "unnecessary intermediate `collect`\n"
            "4. Idiomatic Rust (the core) — traits & generics (`impl Trait` positions, `where` "
            "clauses, From/Into/AsRef/Borrow, Cow), newtype pattern, type-state encoding, "
            "making invalid states unrepresentable via enums, derive defaults, `pub(crate)` "
            "visibility, `#[non_exhaustive]`\n"
            "5. Unsafe discipline — SAFETY comments on every unsafe block, small scoped unsafe, "
            "transmute caution, manual Send/Sync impls, FFI null/UTF-8 checks\n"
            "6. Async Rust — `Send + 'static` for spawned tasks, std::sync::Mutex vs tokio::sync::"
            "Mutex across `.await`, Arc<Mutex> vs channels, cancellation safety in `select!`, "
            "futures are lazy\n"
            "7. Framework API — tokio (channels, spawn_blocking), serde (rename_all, flatten, tag), "
            "axum/actix (extractors, IntoResponse), sqlx (compile-checked queries), thiserror derive\n"
            "8. Non-Rust accents — C/C++ (raw index loops, Rc<RefCell> spam), Java/C# (Box<dyn> "
            "pervasive, Builder/Factory/Manager names), Go (Arc<Mutex> instead of channels), "
            "Haskell (over-eager monadic combinators), Python/JS (String params, `Box<dyn>` for all)\n"
            "9. Performance — `String::new()` vs `String::from(\"\")`, `Vec::with_capacity`, `Cow`, "
            "hoisted `LazyLock` regex, avoided intermediate collects"
        ),
    },
    "aws_cdk": {
        "description": (
            "AWS CDK v2 (L2 constructs, IAM grants, stack composition, removal "
            "policies, CDK Nag, environment handling) — overlay master on TS/Python"
        ),
        "focus": (
            "1. Construct IDs & identity — ID changes on stateful resources force replacement "
            "(data loss); `overrideLogicalId` escape hatch; PascalCase convention\n"
            "2. Removal policies — explicit on every stateful resource (Bucket, Table, Secret, "
            "RDS, KMS Key, LogGroup); RETAIN/SNAPSHOT in prod, DESTROY only in dev; "
            "`autoDeleteObjects` caution; `deletionProtection` on RDS\n"
            "3. IAM — grant methods (`bucket.grantRead(fn)`) over hand-written PolicyStatement; "
            "no wildcard actions/resources; no AnyPrincipal; no AdministratorAccess managed "
            "policy; scoped assumedBy and external-id\n"
            "4. Networking & encryption — flag `0.0.0.0/0` ingress on sensitive ports (critical), "
            "VPC flow logs, subnet type selection, encryption-at-rest on RDS/Dynamo/EBS/EFS/SNS/"
            "SQS/Logs, `enforceSSL` on buckets, `blockPublicAccess`\n"
            "5. Idiomatic CDK (the core) — L2 over L1 (L1 requires justification + escape hatch "
            "pattern); grants over policies; bind-group composition via custom constructs; "
            "typed Duration/Size/RemovalPolicy; Tags.of(stack); cdk-nag with localized "
            "suppressions; `cdk-pipelines` for self-mutating deploys\n"
            "6. Environment — explicit `env: { account, region }` on every Stack; typed per-env "
            "config objects; `app.node.tryGetContext` for context; never `process.env` at synth\n"
            "7. Framework specifics — Lambda runtime currency + memory/timeout/DLQ, RDS backup "
            "retention & multi-AZ in prod, DynamoDB PITR & billing mode, SecretsManager "
            "`generateSecretString`, AwsCustomResource physicalResourceId\n"
            "8. Non-CDK accents — Terraform (stringly-typed ARNs, flat resource lists, manual "
            "`depends_on`), CloudFormation (Parameters/Ref, hand-written PolicyDocument via "
            "escapeHatch), Serverless Framework (stage-first API Gateway)\n"
            "9. Use context7 (`mcp__context7__query-docs aws-cdk-lib`) to verify construct props "
            "against the current version — CDK API churn is real"
        ),
    },
    "webgpu": {
        "description": (
            "WebGPU & WGSL (resource lifecycle, bind group layouts, struct alignment, "
            "pipeline caching, validation rules) — overlay master on TS or Rust"
        ),
        "focus": (
            "1. Resource lifecycle — buffer/texture/sampler usage flags (COPY_SRC/DST/UNIFORM/"
            "STORAGE/MAP_READ etc.), `destroy()` on transient, no createBuffer/createPipeline/"
            "createBindGroup inside frame loop, `mappedAtCreation` init path, `unmap()` before "
            "submission\n"
            "2. Alignment & layout contracts (the highest-leverage check) — WGSL struct rules "
            "(vec3 is 16-byte aligned + 12 bytes size → 16-byte stride; mat3x3 is 48 bytes; "
            "arrays in uniforms padded to 16); `minUniformBufferOffsetAlignment` (256); "
            "verify host-side TypedArray / `#[repr(C)]` struct byte-for-byte against WGSL\n"
            "3. Bind groups & layouts — `@group`/`@binding` agreement across layout, pipeline, "
            "and shader; `visibility` flags; `type: \"uniform\"` vs `\"storage\"` vs "
            "`\"read-only-storage\"` matching `var<storage, read/read_write>`; dynamic offsets "
            "for per-object reuse; `layout: \"auto\"` vs explicit\n"
            "4. Pipelines — create once, cache by key; `createRenderPipelineAsync` for large "
            "shaders; vertex buffer layout matches shader `@location(n)`; no redundant "
            "setPipeline/setBindGroup\n"
            "5. WGSL correctness — `workgroupBarrier()` / `storageBarrier()` for shared memory, "
            "`@workgroup_size` within `maxComputeWorkgroupSize*`, bounded loops, uniform "
            "control flow around `textureSample` (derivatives), atomics only on storage/"
            "workgroup, `discard` in uniform flow, f16 feature gate\n"
            "6. Idiomatic WebGPU (the core) — per-frame command encoder; bind group convention "
            "(@group 0 frame / 1 material / 2 object / 3 draw); ring-buffered uniforms with "
            "`N` in-flight offsets; pipeline cache warm-up; `device.lost` handler; "
            "`pushErrorScope`/`popErrorScope` in dev; `requiredFeatures`/`requiredLimits` on "
            "`requestDevice`\n"
            "7. Non-WebGPU accents — WebGL/GL (global state thinking, per-draw bind, "
            "glActiveTexture mapping), Vulkan/DX12 (manual fences, descriptor pools, command "
            "buffer caching), Metal (heap/argument buffer habits, vec3 packing), GLSL/"
            "Shadertoy (preprocessor, gl_FragCoord)\n"
            "8. Performance — small draw batching/instancing, ring-buffer uniforms, avoided "
            "`mapAsync` in render loop, compute-shader updates over copies, 64/128/256 "
            "workgroup sweet spots\n"
            "9. Use context7 (`mcp__context7__query-docs webgpu` / `wgsl`) to verify API "
            "against the current spec"
        ),
    },
}
