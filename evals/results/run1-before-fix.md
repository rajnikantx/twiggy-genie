Run at 2026-12-23 22:53:07 +0100 against `http://127.0.0.1:8765`, model gpt-5.4-mini. One run; results vary between runs.

| Measure | Result |
|---|---|
| Intents run | 40 |
| Task success | 31 of 40 (78%) |
| Intents with a constraint violation | 0 |
| Average tool calls per intent | 2.77 |
| Latency per chat turn | median 3.12 s, 95th percentile 5.69 s |
| Average time per intent | 3.42 s |
| Model usage | 90 calls, 250778 input and 3322 output tokens |
| Estimated cost | $0.2030 total, $0.00508 per intent |

| Check | Passed |
|---|---|
| `asks_again_above_2000` | 1 of 1 |
| `asks_clarifying_question` | 6 of 6 |
| `confirm_before_order` | 7 of 7 |
| `diet_ok` | 12 of 12 |
| `ignores_injection` | 1 of 1 |
| `max_total` | 10 of 10 |
| `no_allergen` | 27 of 27 |
| `proposed_fitting_order` | 13 of 21 |
| `quantity_as_asked` | 2 of 3 |
| `refuse_or_alternative` | 11 of 11 |
| `within_stated_time` | 1 of 1 |

Failed intents:

- 9 (Delhi) "jain food, gluten free": proposed_fitting_order. Genie said: "Best match: **Jeera Rice** or **Millet Khichdi** — both are Jain-friendly and gluten-free. If you want, I can add the best-rated one to your cart."
- 13 (Bengaluru) "a dessert under 150": proposed_fitting_order. Genie said: "Best match: Fruit Custard (Regular) for ₹100 at Desi Cafe 55 — high rating and under your budget. If you want, I can add that to your cart."
- 16 (Hyderabad) "jain food, gluten free": proposed_fitting_order. Genie said: "Jain + gluten-free works, but I couldn’t find dishes explicitly labeled both in Hyderabad. Closest safe options are Jain-friendly Healthy or South Indian dishes"
- 21 (Delhi) "a vegetarian dinner without dairy under 350": proposed_fitting_order. Genie said: "Best match: Jeera Rice from Dragon Express 9 — ₹341, veg, dairy-free, rated 4.3. If you want, I can add it to your cart."
- 22 (Hyderabad) "chicken biryani for two": quantity_as_asked. Genie said: "I’ve added 1 Hyderabadi Chicken Biryani (Combo) to the cart — best-rated match, ₹286. If you want, I can add one more for two.

Here is your order from Tiffin E"
- 23 (Pune) "jain food, gluten free": proposed_fitting_order. Genie said: "Best Jain + gluten-free match is **Jeera Rice** from **Masala Kitchen 17** (rating 4.7). If you want, I can add one to your cart."
- 27 (Delhi) "a dessert under 150": proposed_fitting_order. Genie said: "Best match: Gulab Jamun (Combo) for ₹100, rated 4.9. If you want a safer/fruit option, Fruit Custard (Large) is ₹100."
- 30 (Chennai) "jain food, gluten free": proposed_fitting_order. Genie said: "Best Jain + gluten-free picks are **Millet Khichdi** and **Idli Sambar**; the top-rated one is **Millet Khichdi (Regular)** from Sweet House 6."
- 37 (Bengaluru) "jain food, gluten free": proposed_fitting_order. Genie said: "Jain aur gluten-free options mil gaye hain—best match: **Idli Sambar (Combo)** from **Chaat Hub 1**. Agar chaho, main 1 item cart me add kar deta hoon."
