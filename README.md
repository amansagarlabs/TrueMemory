# TrueMemory

![TrueMemory — persistent context for intelligent agents](media/truememory-banner.png)

TrueMemory gives AI agents durable memory they can use across conversations, projects, tools, and sessions.

Agents forget. Context gets scattered across chat logs, documents, and project tools. TrueMemory keeps the useful parts close at hand: searchable, persistent, and ready when the next task begins.

## What TrueMemory does

- Stores durable memories, decisions, preferences, and project context
- Retrieves relevant context across sessions
- Connects documents, conversations, coding work, and external tools
- Handles authentication, workspaces, projects, and agent workflows
- Uses PostgreSQL for durable application data and Milvus for vector search

## Built for agents that keep working

TrueMemory is designed for products where continuity matters: research assistants, coding agents, document workflows, support tools, and internal knowledge systems.

The stack is straightforward:

- Next.js for the product interface
- FastAPI for the API and agent services
- Supabase PostgreSQL for production persistence
- Zilliz Cloud / Milvus for semantic retrieval

## Quick links

- [Product docs](docs/README.md)
- [Architecture](docs/architecture/TRUEMEMORY_DOCS_ARCHITECTURE.md)
- [API and agent guides](docs/)
- [Developer setup](DEVELOPMENT.md)
- [License](LICENSE)

## Run it locally

```powershell
git clone https://github.com/amansagarlabs/TrueMemory.git
cd TrueMemory
npm install
```

For environment variables, database migrations, Docker, testing, and deployment, see the [developer setup guide](DEVELOPMENT.md).

## LLM failover configuration

Chat, memory tools, and shared text completion helpers use
`backend/services/llm_router.py`. Providers are tried in configured order, then
by model and key. Configure these **backend-only** variables using the examples
in `backend/.env.example`:

```dotenv
LLM_PROVIDER_ORDER=groq,cerebras,openrouter
GROQ_API_KEYS=
GROQ_MODELS=
CEREBRAS_API_KEYS=
CEREBRAS_MODELS=
OPENROUTER_API_KEYS=
OPENROUTER_MODELS=
OPENROUTER_FREE_ONLY=true
OPENROUTER_REFERER=https://true-memory.vercel.app
LLM_READ_TIMEOUT=30
GROQ_BASE_URL=https://api.groq.com/openai/v1
CEREBRAS_BASE_URL=https://api.cerebras.ai/v1
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
```

Keys and models are comma-separated lists. Copy currently available model IDs
from the providers' catalogs; each OpenRouter model must end in `:free` when
free-only mode is enabled. The legacy `openrouter/free` router ID does not meet
that suffix requirement. Empty provider configurations are skipped. Singular
`*_API_KEY` and `*_MODEL` variables remain supported as fallbacks; plural lists
take precedence. Do not expose keys with `NEXT_PUBLIC_` or commit real secrets.

Authentication/credit failures disable that key across its models;
rate limits honor `Retry-After`. Failover happens before answer output begins.
When every target is cooling down, a request probes the earliest-recovering
target once. It does not retry all unavailable targets. Successful recovery
clears that target's cooldown and resets its consecutive-failure counter.
A stream interrupted after output starts returns a retryable error and never
silently splices another provider's answer onto it. Image inputs are preserved;
the configured models must support the requested image/tool capabilities.

The UI uses **Auto (Groq / Cerebras / OpenRouter)**. Empty, `auto`, and saved
legacy model selections all use the configured router. Ollama is no longer a
chat-generation fallback. Existing deterministic answers and retrieval remain.

At startup, an empty target list emits a warning without preventing the API
from starting. `GET /api/admin/llm-status` uses the existing authenticated admin
allowlists (`ADMIN_USER_IDS` / `ADMIN_EMAILS`) and returns process-local counters
and cooldowns with safe key labels, never credentials. State resets on process
restart and is not shared between workers. Configuration is read lazily and
cached. On Render, apply environment changes with a standard deploy, not
"Restart service", which reuses the running deployment's environment values.

### Privacy and provider approval

Free-tier providers may log prompts. Prompts can contain users' stored memories,
retrieved documents, and tool results. Do not configure a provider's keys/models
until you have approved its data policy for that content. Approval is an
operator responsibility: the router does not infer approval from an API key.
Omit unapproved providers from `LLM_PROVIDER_ORDER` and remove their targets.
**OpenRouter is last in the default order**, and its upstream model hosts also
require policy review. Free-only pricing does not establish privacy suitability.

### Read-only model discovery

From the repository root, with keys securely present in the local process or
local ignored env files, run:

```powershell
python scripts/list_models.py --provider groq
python scripts/list_models.py --provider cerebras
python scripts/list_models.py --provider openrouter
```

Only model IDs go to stdout. Errors go to stderr without keys, response bodies,
or connection strings. OpenRouter output is always restricted to `:free` IDs.
The equivalent Docker entrypoint is `python scripts/list_models.py` from `/app`;
it is included under `backend/scripts/` because Render builds the backend
directory. This script never sends prompts or user memories.

On December 8, 2026, the script returned these candidates, in suggested order
for general reasoning quality (not benchmarked by this repository):

```dotenv
# Candidates only: do not enable until their data policies are suitable.
OPENROUTER_MODELS=nvidia/nemotron-3-ultra-550b-a55b:free,google/gemma-4-31b-it:free
```

The [Nemotron endpoint](https://openrouter.ai/nvidia/nemotron-3-ultra-550b-a55b:free)
explicitly prohibits uploading confidential or personal information and discloses
logging for product improvement. It is unsuitable for ordinary personal-memory
traffic; the candidate above is for non-sensitive evaluation only. The
[Gemma endpoint](https://openrouter.ai/google/gemma-4-31b-it:free) supports image
input and native function calling; review its selected host's policy too.
Groq and Cerebras discovery could not be verified here because their keys were
not present locally. No model IDs were invented for those providers. Run the
commands above before setting their comma-separated `*_MODELS` lists.

### Render checklist and verification

1. Approve provider data policies and discover the current model IDs. Configure
   keys privately in Render; never paste keys into commands or repository files.
2. Set `APP_ENV=production`, `AUTH_COOKIE_SECURE=true`,
   `CORS_ORIGINS=https://true-memory.vercel.app`, and `USE_DOCKER_POSTGRES=false`.
   Set provider order, models, free-only policy, timeout, and optional API roots
   using the examples above. No local inference service is required.
3. Review/merge the code, then use Render's standard **Deploy latest commit**
   after saving environment changes. Do not use **Restart service** to apply
   new variables. See [Render's deploy options](https://render.com/docs/deploys).
4. Keep backend root `backend`, Docker command
   `uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}`, and health path `/health`.
   `/health` does not query the database; `/readiness` checks database readiness.
5. Run these public checks from PowerShell after the deploy:

```powershell
curl.exe -fsS https://truememory.onrender.com/health
curl.exe -fsS https://truememory.onrender.com/readiness
curl.exe -i -X OPTIONS https://truememory.onrender.com/api/v1/query/stream -H "Origin: https://true-memory.vercel.app" -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: content-type,authorization,x-aman-platform"
```

Then sign in through the application and verify a non-sensitive Auto request
and its provider/model badge. Inspect `/api/admin/llm-status` through an
authenticated admin session without exporting session tokens. Database outages
return generic 503 responses with `Retry-After`; rejected preflights are logged
at the outer boundary. Unsupported `citations_required=true` or custom
`max_results` return 422. Production env values were not changed by this work.

Tests use mocked HTTP transports and require no provider keys:

```powershell
python -m pytest backend/tests/test_llm_router.py backend/tests/test_llm_router_http.py backend/tests/test_production_boundary.py backend/tests/test_list_models.py -q
```

## Development status

TrueMemory is an active product codebase. The public interface, API, memory services, authentication, workspace model, and agent tooling live in this repository.

## Contributing

Issues, focused pull requests, and practical feedback are welcome. Start with [DEVELOPMENT.md](DEVELOPMENT.md), then open an issue if a larger change needs discussion.

## License

See [LICENSE](LICENSE).
