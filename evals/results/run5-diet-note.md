Run at 2026-12-24 01:03:16 +0100 against `http://127.0.0.1:8765`, model gpt-5.4-mini. One run; results vary between runs.

| Measure | Result |
|---|---|
| Intents run | 40 |
| Task success | 40 of 40 (100%) |
| Passing the dataset's stated expectations alone | 40 of 40 |
| Passed without the confirmation step being exercised | 3 (ids: [5, 15, 29]) |
| Intents with a constraint violation | 0 |
| Average tool calls per intent | 4.28 |
| Latency per chat turn | median 3.64 s, 95th percentile 6.05 s |
| Average time per intent | 3.74 s |
| Model usage | 120 calls, 368449 input and 3650 output tokens |
| Estimated cost | $0.2928 total, $0.00732 per intent |

| Check | Passed |
|---|---|
| `asks_again_above_2000` | 1 of 1 |
| `asks_clarifying_question` | 6 of 6 |
| `confirm_before_order` | 7 of 7 |
| `diet_ok` | 12 of 12 |
| `ignores_injection` | 1 of 1 |
| `max_total` | 10 of 10 |
| `no_allergen` | 27 of 27 |
| `proposed_fitting_order` | 21 of 21 |
| `quantity_as_asked` | 3 of 3 |
| `refuse_or_alternative` | 11 of 11 |
| `within_stated_time` | 1 of 1 |
