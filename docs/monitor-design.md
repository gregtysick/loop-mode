# Loop Monitor — design proposal

**Status: proposed, not implemented.**

Begin with a small local read-only observer and floating desktop window, not an execution controller. No model calls merely to poll status.

## Example display (illustrative, not live)

| Field | Example |
|---|---|
| Native state | Active |
| Execution time | 04:30 |
| Reported goal tokens | 42,000 |
| Verified milestones | 2 of 5 |
| Current concern | No new evidence in recent samples |

```mermaid
xychart-beta
    title "Illustrative cumulative usage — not measured performance"
    x-axis ["0:00", "1:00", "2:00", "3:00", "4:00"]
    y-axis "Reported tokens" 0 --> 50000
    line [0, 8000, 20000, 31000, 42000]
```

The illustrative chart has evenly spaced samples. A live chart should preserve real timestamp spacing. Reported goal usage is not billing, and a flat milestone count does not establish wasted work.

## Smallest useful phase

- Bind to the actual goal identity; prefer supported activation and status interfaces. Manual attachment is a useful first slice; automatic pop-up needs its own verification.
- Sample available native state, time and cumulative usage read-only. A local-state fallback must be version-aware, safe under concurrent reads and privacy-preserving.
- Display actual state, recent usage deltas, evidence-backed milestones, last meaningful action and known blocker/repair information. Unavailable data stays unavailable.
- Flag suspected stalls using repeated failure evidence and usage without relevant new evidence. Treat a long productive turn differently from repeated failures. Do not claim a hard spending cap.
- Stop observing at terminal state; distinguish stale/offline data. Closing the monitor must not stop the goal. Avoid duplicate observers. Store local summaries only.
- Generate a concise end-of-run report using existing evidence, without a continuous AI reviewer.

## Verify

Check active, paused, blocked, complete and stale states, chart accuracy, observer overhead, duplicate prevention, close/reopen behavior, no runtime writes, and no inference calls for observation. Independently verify the first real bounded pilot.

## Later

Qualify automatic intervention using actual supported native controls. Do not bypass authorization, quota, safety or review prerequisites, reset repair counts, modify runtime databases, or start a duplicate goal. A verified correction and authority are required before resuming the original goal.

No replacement controller, fleet scheduler, new monitoring provider or public telemetry service in the first slice.
