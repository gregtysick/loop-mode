# Loop Mode

**Make native AI goals more productive — not merely more persistent.**

[![Status](https://img.shields.io/badge/status-in%20development-2864a7)](docs/roadmap.md)
[![Approach](https://img.shields.io/badge/approach-native%20first-28784b)](docs/workflow.md)
[![Monitor](https://img.shields.io/badge/Loop%20Monitor-planned-a66b15)](docs/monitor-design.md)

Loop Mode is a native-first workflow for preparing, executing and verifying durable AI-agent goals. It helps an agent pursue a real outcome across turns, avoid pointless retries, preserve evidence and stop when work is genuinely complete or blocked.

It is **not another execution engine**. The underlying runtime already knows how to continue a goal. Loop Mode improves the objective, verification, recovery decisions and visibility around that capability.

> **Development status — December 2026:** The Codex workflow has passed scoped internal functional qualification, including native activation, automatic continuation and supported same-goal recovery. This local branch contains an unreleased Loop Monitor candidate; independent review and public release remain pending. Practical efficiency and unattended recovery remain under development.

For local candidate setup and limitations, see [Loop Monitor instructions](docs/monitor-candidate.md). This candidate requires Python with Tkinter and has no installer.

## The problem

Persistence is not progress. An AI agent can revisit the same unresolved problem, consume resources, or stop without proving its result.

Loop Mode aims for observable outcomes, concise goal contracts, meaningful evidence checkpoints, bounded authorized repairs, and clear completion or hold conditions. Simple tasks still use ordinary execution.

## Architecture

```mermaid
flowchart TD
    U["Your request"] --> R["Thin keyword router<br/>Optional skill"]
    R --> W["Loop Mode workflow<br/>Prepare an exact verifiable goal"]
    W --> A{"Ready and authorized?"}
    A -->|No| D["Clarify or hold"]
    A -->|Yes| G["Native Goal Mode<br/>Runtime performs the work"]
    G --> V["Evidence checkpoints"]
    V -->|Useful work remains| G
    V -->|Verified result| C["Complete"]
    V -->|Genuine blocker| H["Bounded recovery or hold"]
    H -->|Verified correction and authority| G
    G -.-> M["Loop Monitor<br/>Planned"]
    V -.-> M
    classDef runtime fill:#dceafd,stroke:#2864a7,color:#153556;
    classDef outcome fill:#d7efdf,stroke:#28784b,color:#163c27;
    classDef future fill:#fff0cd,stroke:#a66b15,color:#55380d;
    class R,W,G runtime;
    class C outcome;
    class M future;
```

The skill is intentionally thin: recognize a phrase such as **Use Loop Mode** and point to the workflow. A standalone skill is optional; an existing skill can route to the same workflow. Runtime-specific instructions use the runtime's actual supported native controls. There is no second agent doing the same work.

## When the agent gets stuck

```mermaid
flowchart TD
    A["Native goal working"] --> B["Problem detected"]
    B --> C{"Genuine unavailable prerequisite,<br/>authority, quota or safety?"}
    C -->|Yes| H["Hold affected work"]
    C -->|No| R["One authorized repair"]
    R --> T{"Verified fixed?"}
    T -->|Yes| A
    T -->|No| S{"Distinct justified second attempt?"}
    S -->|Yes| R2["One additional repair"]
    S -->|No| H
    R2 --> T2{"Verified fixed?"}
    T2 -->|Yes| A
    T2 -->|No| H
    H --> E["Preserve evidence and obtain correction"]
    E -->|Ready and authorized| N["Resume same native goal"]
    N --> A
    classDef hold fill:#fff0cd,stroke:#a66b15,color:#55380d;
    classDef work fill:#d7efdf,stroke:#28784b,color:#163c27;
    class H,E hold;
    class A,N work;
```

A prose hold is not proof of native pause. Verify actual runtime state. Use supported owner/runtime controls when necessary; unattended intervention is not yet established.

## Learning from real execution

An internal engineering pilot continued automatically, produced useful planning artifacts and stopped on an unresolved independent-review prerequisite. The lesson: successful continuation does not by itself establish efficiency. Observe verified progress and resource use together, identify repeated investigations and preserve evidence. Do not claim savings without a comparable baseline.

## Loop Monitor — next proposed phase

A small local floating window would observe native status and checkpoint evidence without making AI calls simply to poll progress.

```mermaid
flowchart LR
    G["Native runtime"] --> O["Read-only observation"]
    E["Verified task checkpoints"] --> O
    O --> P["Live progress and usage"]
    O --> S["Suspected stall or actual hold"]
    P --> W["Floating Loop Monitor"]
    S --> W
    S -.-> R["Later: qualified intervention"]
```

Planned display: task, runtime, native state, execution time, reported cumulative tokens and deltas, verified milestones, last meaningful action, and available blocker/repair information. Closing the monitor must not stop the goal. Watching a goal must not start another one.

See the [monitor design proposal](docs/monitor-design.md).

## Roadmap

| Phase | Outcome | Status |
|---|---|---|
| 1 | Codex native-first goal preparation, continuation and bounded recovery | Internally qualified |
| 2 | Read-only Loop Monitor, live timeline, usage and evidence-based alerts | Proposed |
| 3 | Qualified automatic intervention and recovery | Proposed |
| 4 | Additional runtime adapters, including Hermes | Future |

See the [workflow reference](docs/workflow.md) and [roadmap](docs/roadmap.md). Public skill packaging, executable monitoring, installation instructions, licensing and distribution are not finalized. No code release or open-source license is implied by public visibility.

---

**Project by Greg Tysick.** A portfolio exploration of practical agent engineering, observable automation and reliable AI execution. Build the smallest useful capability, test it against real work, and improve from evidence.
