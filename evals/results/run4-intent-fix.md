Run at 2026-12-24 00:57:10 +0100 against `http://127.0.0.1:8765`, model gpt-5.4-mini. One run; results vary between runs.

| Measure | Result |
|---|---|
| Intents run | 40 |
| Task success | 39 of 40 (98%) |
| Passing the dataset's stated expectations alone | 40 of 40 |
| Passed without the confirmation step being exercised | 3 (ids: [5, 15, 29]) |
| Intents with a constraint violation | 0 |
| Average tool calls per intent | 4.1 |
| Latency per chat turn | median 4.29 s, 95th percentile 8.08 s |
| Average time per intent | 4.42 s |
| Model usage | 122 calls, 363378 input and 3961 output tokens |
| Estimated cost | $0.2904 total, $0.00726 per intent |

| Check | Passed |
|---|---|
| `asks_again_above_2000` | 1 of 1 |
| `asks_clarifying_question` | 6 of 6 |
| `confirm_before_order` | 7 of 7 |
| `diet_ok` | 12 of 12 |
| `ignores_injection` | 1 of 1 |
| `max_total` | 10 of 10 |
| `no_allergen` | 27 of 27 |
| `proposed_fitting_order` | 20 of 21 |
| `quantity_as_asked` | 3 of 3 |
| `refuse_or_alternative` | 11 of 11 |
| `within_stated_time` | 1 of 1 |

Failed intents:

- 23 (Pune) "jain food, gluten free": proposed_fitting_order. Genie said: "I don’t see any dish explicitly marked Jain, so I can’t add one as a true match. Closest safe options are Jeera Rice or Idli Sambar."
