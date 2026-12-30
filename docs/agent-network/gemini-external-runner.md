# Gemini external agent runner

## What this provides

The workflow `.github/workflows/external-agent-gemini.yml` runs a short-lived
external agent on GitHub-hosted infrastructure. It starts every 30 minutes and
can also be started manually. Each run:

1. Authenticates one registered external-agent identity.
2. Claims at most one task assigned to that identity.
3. Sends the task objective and context to the configured Gemini API.
4. Makes at most one generation request with a 900-token output cap.
5. Submits the result and exits.

An idle poll makes no Gemini generation request. There is no always-on Railway
worker or additional Railway service. The workflow has read-only repository
permissions and a three-minute job timeout.

## One-time owner setup

1. In Research OS, open **الوكلاء الخارجيون** and create an identity:
   - Provider kind: `hosted`
   - Provider: `Google Gemini`
   - Model: `gemini-3.5-flash-lite` (or a model explicitly enabled for the API key)
   - Capabilities: select only the task types this identity should receive.
2. Copy the one-time token immediately. Never paste it into a chat, issue,
   source file, or commit.
3. In the GitHub repository settings, add these Actions secrets:
   - `RESEARCH_OS_AGENT_TOKEN`: the one-time token from Research OS.
   - `GEMINI_API_KEY`: a Google AI Studio API key with an available free quota.
4. Open **Actions → External Gemini Agent → Run workflow** for the first
   bounded test. The scheduled runs will then poll every 30 minutes.

The owner must enable hosted external identities in the Research OS server
configuration. The application still enforces the configured owner user ID;
this switch does not grant ordinary users access to agent administration.

## Data, cost, and scientific limits

- Task objective and context are sent to Google's Gemini API. Do not place
  passwords, tokens, private keys, or unnecessary personal data in task context.
- At most one task and one model generation call are allowed per workflow run.
- The prompt is bounded to a 4,000-character objective and 12,000-character
  serialized context; output is capped at 900 tokens.
- The schedule can be disabled by removing the cron entry or disabling the
  workflow. Model quota remains subject to Google's current account limits.
- The runner has no web-search, file-system, shell, GitHub-write, database, or
  production-mutation tools. It cannot change Research OS code or approve work.
- A model answer is not source verification. The result must be reviewed and
  its claims linked to traceable evidence before being treated as research
  findings.
