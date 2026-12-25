# Model Profiles

Model profiles control which Claude model each Engineer agent uses. This allows balancing quality vs token spend, or inheriting the currently selected session model.

## Profile Definitions

| Agent | `quality` | `balanced` | `budget` | `adaptive` | `inherit` |
|-------|-----------|------------|----------|------------|-----------|
| planner | opus | opus | sonnet | opus | inherit |
| executor | opus | sonnet | sonnet | sonnet | inherit |
| phase-researcher | opus | sonnet | haiku | sonnet | inherit |
| debugger | opus | sonnet | sonnet | opus | inherit |
| codebase-mapper | sonnet | haiku | haiku | haiku | inherit |
| verifier | sonnet | sonnet | haiku | sonnet | inherit |
| plan-checker | sonnet | sonnet | haiku | haiku | inherit |
| integration-checker | sonnet | sonnet | haiku | haiku | inherit |
| nyquist-auditor | sonnet | sonnet | haiku | haiku | inherit |
| debug-session-manager | opus | sonnet | sonnet | opus | inherit |
| security-auditor | opus | sonnet | sonnet | opus | inherit |
| code-reviewer | opus | sonnet | sonnet | sonnet | inherit |
| code-fixer | opus | sonnet | sonnet | sonnet | inherit |
| doc-writer | opus | sonnet | haiku | sonnet | inherit |
| ui-researcher | opus | sonnet | haiku | sonnet | inherit |
| pattern-mapper | sonnet | sonnet | haiku | haiku | inherit |
| ui-checker | sonnet | sonnet | haiku | haiku | inherit |
| ui-auditor | sonnet | sonnet | haiku | haiku | inherit |
| doc-verifier | sonnet | sonnet | haiku | haiku | inherit |
| dom-verifier | sonnet | sonnet | haiku | haiku | inherit |

The orchestrator resolves the model and passes it on each spawn. Agent files never
name a model: the sources carry no `model:` key and the installer removes one if present.
On Claude, `agents.<role>.model` in `.planning/config.yaml` overrides the profile for one role.
Codex reads its native agent definitions instead of this table.

## Per-Phase-Type Model Map 

`.planning/config.json` accepts a coarse per-**phase-type** map under the `models` key. Use this when you want tuning at the phase level ("Opus for planning and execution, Sonnet for the rest") without learning the agent taxonomy.

```json
{
  "model_profile": "balanced",
  "models": {
    "planning": "opus",
    "discuss": "opus",
    "research": "sonnet",
    "execution": "opus",
    "verification": "sonnet",
    "completion": "sonnet"
  },
  "model_overrides": {
    "codebase-mapper": "haiku"
  }
}
```

### Phase-type → agent mapping

| Phase type | Agents |
|---|---|
| `planning` | planner, pattern-mapper |
| `discuss` | (no subagent) |
| `research` | phase-researcher, codebase-mapper, ui-researcher |
| `execution` | executor, debugger, doc-writer |
| `verification` | verifier, plan-checker, integration-checker, nyquist-auditor, ui-checker, ui-auditor, doc-verifier, code-reviewer |
| `completion` | (reserved — no subagent today) |

### Resolution precedence (highest to lowest)

1. **Per-agent `model_overrides[agent]`** — full IDs accepted; targeted exceptions
2. **Phase-type `models[phase_type]`** — tier alias only (`opus` / `sonnet` / `haiku` / `inherit`)
3. **Profile table** — the per-agent column from the active `model_profile`
4. **Runtime default** — when nothing else applies

Steps 2–4 select the *tier*; a `model_profile_overrides.<runtime>.<tier>` entry then
maps that tier to a concrete model (honored on the claude runtime as well, so
pinning composes with tiering instead of replacing it).

### Why two layers above the profile?

- **Profile** is a global tier strategy (everyone runs balanced).
- **`models`** is coarse phase-level tuning without learning agent names.
- **`model_overrides`** is per-agent precision (e.g. force `haiku` on `codebase-mapper` for a fan-out).

The three layers compose: `models` defaults a phase, `model_overrides` carves an exception out of it.

## Profile Philosophy

**quality** - Maximum reasoning power
- Opus for all decision-making agents
- Sonnet for read-only verification
- Use when: quota available, critical architecture work

**balanced** (default) - Smart allocation
- Opus only for planning (where architecture decisions happen)
- Sonnet for execution and research (follows explicit instructions)
- Sonnet for verification (needs reasoning, not just pattern matching)
- Use when: normal development, good balance of quality and cost

**budget** - Minimal Opus usage
- Sonnet for anything that writes code
- Haiku for research and verification
- Use when: conserving quota, high-volume work, less critical phases

**adaptive** — Role-based cost optimization
- Opus for planning and debugging (where reasoning quality has highest impact)
- Sonnet for execution, research, and verification (follows explicit instructions)
- Haiku for mapping, checking, and auditing (high volume, structured output)
- Use when: optimizing cost without sacrificing plan quality, solo development on paid API tiers

**inherit** - Follow the current session model
- All agents resolve to `inherit`
- Best when you switch models interactively
- Use when: you want Engineer to follow your currently selected runtime model

## Using Non-Claude Runtimes (Codex)

When installed for a non-Claude runtime, the Engineer installer sets `resolve_model_ids: "omit"` in `~/.engineer/defaults.json`. This returns an empty model parameter for all agents, so each agent uses the runtime's default model. No manual setup is needed.

To assign different models to different agents, add `model_overrides` with model IDs your runtime recognizes:

```json
{
  "resolve_model_ids": "omit",
  "model_overrides": {
    "planner": "o3",
    "executor": "o4-mini",
    "debugger": "o3",
    "codebase-mapper": "o4-mini"
  }
}
```

The same tiering logic applies: stronger models for planning and debugging, cheaper models for execution and mapping.

## Advisor Tool (Claude Code)

Claude Code (v2.1.98+) can pair the session's executor model with a stronger **advisor** model that it consults mid-generation for strategy and course-correction (Anthropic's [advisor tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/advisor-tool)). This is a host-runtime feature, not an Engineer setting — Engineer selects each agent's *executor* model through the profile/tier system above; Claude Code supplies the advisor.

Set it once at the session level with `/advisor <model>` (or the `advisorModel` setting / `--advisor` flag). **Subagents inherit the session advisor automatically**, so every Engineer subagent an orchestrator spawns gets the same advisor with no per-agent configuration. It composes cleanly with Engineer's tiering: the profile keeps executors cheap where the work is mechanical, and the advisor adds a stronger reviewer inline on the turns that benefit.

### Candidate pairings

Per Anthropic's advisor-tool docs the advisor must be at least as capable as the executor. Candidate pairings by profile — evaluate on your own workload; the quality/cost characterizations below are Anthropic-reported, not Engineer guarantees:

| Profile | Typical executors | Candidate advisor | Rationale (per Anthropic docs) |
|---|---|---|---|
| `budget` | Haiku / Sonnet | Fable 5 or Opus | A step up in intelligence over Haiku alone, at lower cost than switching the executor to a larger model |
| `balanced` | Sonnet | Fable 5 or Opus | A quality lift at similar or lower total cost than Sonnet-solo on complex tasks |
| `quality` / `adaptive` | Opus (planning), Sonnet | Fable 5 or Opus | Marginal on turns already at top capability; most valuable on the Sonnet-executor agents |

Fable 5 is a valid advisor for Haiku 4.5, Sonnet 4.6/5, and Opus 4.8 executors, so it pairs with any tier a profile assigns.

### When it's worth enabling

- **Worth it:** long, multi-step agent loops where the plan matters but most turns are mechanical — e.g. `execute-phase` and `debug`. Anthropic's docs note advisor prompt-caching pays off at roughly three or more advisor calls, which these long loops make.
- **Skip it:** short, one-shot agents (mappers, quick audits, single-file checks) — there is little to plan, and the advisor adds cost without a commensurate quality gain.

### Constraint: session-level only (today)

The advisor is a single session-wide setting inherited by all subagents; there is **no per-agent advisor selection**, so Engineer cannot vary the advisor by role the way it varies the executor model (e.g. "no advisor on the Haiku mapper, a Fable 5 advisor on the Sonnet executor"). Pick one session advisor that fits the most valuable agents in your run.

## Dynamic Routing with Failure-Tier Escalation 

When `dynamic_routing.enabled = true` in `.planning/config.json`, the resolver picks a model from a tier-mapped table based on the agent's *default tier* (light / standard / heavy) and escalates to the next tier up on orchestrator-detected soft failure.

```json
{
  "dynamic_routing": {
    "enabled": true,
    "tier_models": {
      "light":    "haiku",
      "standard": "sonnet",
      "heavy":    "opus"
    },
    "escalate_on_failure": true,
    "max_escalations": 1
  }
}
```

**Agent default tiers** (each agent in `MODEL_PROFILES` declares one):

| Tier | Agents | Use case |
|---|---|---|
| `light` | codebase-mapper, pattern-mapper, plan-checker, integration-checker, nyquist-auditor, ui-checker, ui-auditor, doc-verifier | Cheap/fast — pure mappers, scanners, low-stakes audits |
| `standard` | executor, phase-researcher, verifier, doc-writer, ui-researcher | Default workhorse — research, writing, primary verification |
| `heavy` | planner, debugger | Deep reasoning — already at top, can't escalate further |

**Escalation flow** (orchestrator-driven):

1. Orchestrator spawns agent with `attempt: 0` → resolver returns `tier_models[default_tier]`
2. If orchestrator marks the result a soft failure, it re-spawns with `attempt: 1` → resolver returns `tier_models[next_tier_up]`
3. `max_escalations` caps total retries (default 1). Beyond the cap the resolver returns the cap-tier model so the orchestrator can log without burning further budget.
4. Hard failures (exceptions) bypass escalation and surface immediately.

**Precedence with other tier sources** (highest → lowest):

1. `model_overrides[<agent>]` — full ID, always wins
2. `dynamic_routing.tier_models[escalated_tier]` — when `enabled: true`
3. `models[<phase_type>]` — coarse phase-level 
4. `model_profile` — global tier strategy

When `dynamic_routing.enabled = false` (default), behavior is identical to today.

## Resolution Logic

Orchestrators resolve model before spawning. The full precedence ladder
is (highest → lowest):

```text
1. Read .planning/config.json
2. Check model_overrides[<agent>] (full IDs accepted; targeted exceptions)
3. If dynamic_routing.enabled, return tier_models[escalated_tier]
   (see §Dynamic Routing — escalation steps tier up per attempt counter)
4. If no dynamic_routing match, check models[phase_type] for a phase-type tier
   (see §Per-Phase-Type Model Map for the agent → phase-type mapping)
5. Check model_profile_overrides.<runtime>.<tier> for a per-tier model override
   (honored on the claude runtime too; verbatim unless it maps to the
   current tier alias)
6. If no phase-type slot, look up agent in profile table
7. Pass model parameter to Task call
```

`model` and `effort` resolve through different mechanisms at different
times — they do not share the ladder above. `model` resolves at runtime,
per spawn, from `.planning/config.json`; a config change takes effect on
the next spawn. `effort` (claude runtime) has its own cascade
(`agent_overrides` → `routing_tier_defaults` → `default`; see
`docs/CONFIGURATION.md` § "Where effort actually reaches") and is baked at
install time into the `effort:` frontmatter key of
`~/.claude/agents/*.md` — Claude Code's Agent tool has no per-spawn
effort parameter, so per-agent frontmatter is the only channel. An effort
config change has no effect until `engineer_run effort sync --apply`
re-syncs the agent files. Codex agents instead pin
`model_reasoning_effort` in `~/.codex/agents/*.toml` at install time.

## Per-Agent Overrides

Override specific agents without changing the entire profile:

```json
{
  "model_profile": "balanced",
  "model_overrides": {
    "executor": "opus",
    "planner": "haiku"
  }
}
```

Overrides take precedence over the profile. Valid values: `opus`, `sonnet`, `haiku`, `fable`, `inherit`, or any fully-qualified model ID (e.g., `"o3"`, `"openai/o3"`). `fable` is a Claude Code Agent-tool alias, not an Engineer profile tier — it has no column in the profile table above.

On the Claude runtime, fully-qualified Claude model IDs are honored as explicit generation pins: an ID that names the current tier default (e.g. `"claude-sonnet-5"`) resolves to its tier alias — the same model in the form the Agent tool always accepts — while any other ID (e.g. `"claude-opus-4-7"`) resolves verbatim, with a warn-once stderr note that setups accepting only tier aliases will not honor a full ID. To pin a generation for a whole tier rather than one agent, set `model_profile_overrides.claude.<tier>` (see docs/CONFIGURATION.md — Runtime-Aware Profiles).

## Switching Profiles

Runtime: `/set-profile <profile>`

Per-project default: Set in `.planning/config.json`:
```json
{
  "model_profile": "balanced"
}
```

## Design Rationale

**Why Opus for planner?**
Planning involves architecture decisions, goal decomposition, and task design. This is where model quality has the highest impact.

**Why Sonnet for executor?**
Executors follow explicit PLAN.md instructions. The plan already contains the reasoning; execution is implementation.

**Why Sonnet (not Haiku) for verifiers in balanced?**
Verification requires goal-backward reasoning - checking if code *delivers* what the phase promised, not just pattern matching. Sonnet handles this well; Haiku may miss subtle gaps.

**Why Haiku for codebase-mapper?**
Read-only exploration and pattern extraction. No reasoning required, just structured output from file contents.

**Why pass `opus` directly instead of `inherit`?**
An `inherit` result follows the session, so a planner started from a Sonnet session would silently run on Sonnet. Engineer returns `"opus"` for opus-tier agents so the profile decides. If an organization blocks the version behind the `opus` alias, set `agents.<role>.model` to `inherit` or to an allowed model.

**Why `inherit` profile?**
Some runtimes let users switch models at runtime (`/model`). The `inherit` profile keeps all Engineer subagents aligned to that live selection.
