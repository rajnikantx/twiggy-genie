"""Genie's decisions that must not depend on the model.

Whether the user said yes, whether to ask before acting, what limits the user
stated in chat, and whether a cart respects them are all decided here, in plain
code. The model words the replies and picks dishes; it does not get a vote on
these.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from twiggy.commerce import guardrails
from twiggy.commerce.profile_rules import known_allergens

# --- yes / no ----------------------------------------------------------------

_YES = {"yes", "y", "yep", "yeah", "yup", "ok", "okay", "sure", "confirm", "confirmed",
        "haan", "han", "haanji", "ha", "ji", "theek", "thik", "theek hai", "thik hai",
        "kar do", "kardo", "order kar do", "go ahead", "go for it", "do it", "place it", "place order",
        "place the order", "order it", "sounds good", "looks good", "perfect", "done",
        "हाँ", "हां", "हा", "जी", "जी हाँ", "जी हां", "ठीक", "ठीक है", "कर दो",
        "ऑर्डर कर दो", "ऑर्डर करो", "पक्का"}
_REPLACE_YES = _YES | {"replace", "replace it", "replace cart", "replace the cart",
                       "switch", "switch it", "yes replace", "yes replace it", "badal do"}
_CANCEL_YES = _YES | {"cancel it", "cancel order", "cancel the order", "yes cancel",
                      "yes cancel it", "cancel kar do"}
_NO = {"no", "n", "nope", "nah", "cancel", "stop", "nahi", "nahin", "mat karo", "rehne do",
       "dont", "do not", "not now", "never mind", "nevermind", "leave it",
       "नहीं", "नही", "ना", "मत करो", "रहने दो", "कैंसल", "रद्द", "रुक जाओ"}
_KEEP_NO = (_NO - {"cancel"}) | {"keep", "keep it", "keep order", "keep the order",
                                 "dont cancel", "do not cancel", "cancel mat karo"}
_FILLER = {"please", "pls", "thanks", "thank", "you", "genie", "bhai", "yaar", "it", "that",
           "is", "fine", "great", "then", "now", "and", "the", "order", "go", "ahead",
           "प्लीज", "कृपया", "भाई", "यार", "ऑर्डर", "जीनी", "कर", "दो"}

_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _normalize_digits(text: str) -> str:
    return text.translate(_DEV_DIGITS)


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9\u0900-\u097f₹ ]+", " ", _normalize_digits(text).lower().replace("'", "")).split()


def _only(text: str, phrases: set[str]) -> bool:
    """True when the whole message is one of `phrases`, plus filler words only.

    "yes please" is a yes. "yes but make it two" is not: it carries a change,
    so the cart has to be previewed again before anything is ordered.
    """
    words = _words(text)
    if not words or len(words) > 6:
        return False
    joined = " ".join(words) + " "
    if not any(joined.startswith(phrase + " ") for phrase in phrases):
        return False
    allowed = _FILLER | {word for phrase in phrases for word in phrase.split()}
    return all(word in allowed for word in words)


def is_yes(text: str) -> bool:
    return _only(text, _YES) and not _only(text, _NO)


def is_replace_yes(text: str) -> bool:
    return _only(text, _REPLACE_YES) and not _only(text, _NO)


def is_cancel_yes(text: str) -> bool:
    return _only(text, _CANCEL_YES) and not _only(text, _KEEP_NO)


def is_keep_order(text: str) -> bool:
    return _only(text, _KEEP_NO)


def is_no(text: str) -> bool:
    return _only(text, _NO)


# --- limits the user states in chat ------------------------------------------

@dataclass
class Constraints:
    """Limits said in the conversation. They can only ever get tighter."""
    max_total: int | None = None
    max_eta_minutes: int | None = None
    avoid_allergens: list[str] = field(default_factory=list)

    def tighten(self, other: "Constraints") -> None:
        for name in ("max_total", "max_eta_minutes"):
            new, old = getattr(other, name), getattr(self, name)
            if new is not None and (old is None or new < old):
                setattr(self, name, new)
        for allergen in other.avoid_allergens:
            if allergen not in self.avoid_allergens:
                self.avoid_allergens.append(allergen)

    def reset_order_limits(self) -> None:
        """Clear per-order price/time caps (e.g. after placing an order), keeping allergens."""
        self.max_total = None
        self.max_eta_minutes = None

    def to_dict(self) -> dict:
        return {"max_total": self.max_total, "max_eta_minutes": self.max_eta_minutes,
                "avoid_allergens": list(self.avoid_allergens)}

    @classmethod
    def from_dict(cls, raw: dict | None) -> "Constraints":
        raw = raw or {}
        return cls(raw.get("max_total"), raw.get("max_eta_minutes"),
                   list(raw.get("avoid_allergens") or []))


_PRICE = re.compile(r"\b(?:under|below|within|less than|max(?:imum)?|upto|up to|budget(?: of)?)"
                    r"\s*(?:rs\.?|inr|₹)?\s*(\d{2,5})\b(?!\s*(?:min|minute))")
_TIME = re.compile(r"\b(?:in|within|under)\s*(\d{1,3})\s*(?:min|minute)")
# Hinglish: "250 ke andar", "200 rupees tak", "300 se kam", "30 minute mein".
_PRICE_HI = re.compile(r"(?:rs\.?|inr|₹)?\s*\b(\d{2,5})\s*(?:rs\.?|rupees?|rupaye)?\s*"
                       r"(?:ke andar|ke under|se kam|tak)\b")
_TIME_HI = re.compile(r"\b(\d{1,3})\s*(?:min|minute)s?\s*(?:mein|me|ke andar)\b")
# Devanagari Hindi: "300 के अंदर", "250 रुपये से कम", "300 तक", "30 मिनट में".
_PRICE_HI_DEV = re.compile(
    r"(?:rs\.?|inr|₹)?\s*(\d{2,5})\s*(?:रुपये|रुपए|रु\.?|rs\.?)?\s*"
    r"(?:के अंदर|के नीचे|से कम|तक)")
_TIME_HI_DEV = re.compile(r"(\d{1,3})\s*(?:मिनट|min)\s*(?:में|के अंदर)")
_HINDI_ALLERGENS: dict[str, tuple[str, ...]] = {
    "मूंगफली": ("peanut",), "मुंगफली": ("peanut",), "पीनट": ("peanut",), "पीनट्स": ("peanut",),
    "काजू": ("tree_nut",), "बादाम": ("tree_nut",), "पिस्ता": ("tree_nut",), "अखरोट": ("tree_nut",),
    "मेवा": ("peanut", "tree_nut"), "नट्स": ("peanut", "tree_nut"),
    "दूध": ("dairy",), "दही": ("dairy",), "पनीर": ("dairy",), "घी": ("dairy",),
    "मक्खन": ("dairy",), "क्रीम": ("dairy",), "डेयरी": ("dairy",), "चीज": ("dairy",),
    "गेहूं": ("gluten",), "गेहूँ": ("gluten",), "मैदा": ("gluten",), "आटा": ("gluten",), "ग्लूटेन": ("gluten",),
    "सोया": ("soy",), "सोयाबीन": ("soy",),
    "अंडा": ("egg",), "अंडे": ("egg",), "अण्डा": ("egg",),
    "झींगा": ("shellfish",), "प्रॉन": ("shellfish",), "शेलफिश": ("shellfish",),
}
_AVOID_HI_DEV = re.compile(
    r"(?:बिना|बगैर)\s+([\u0900-\u097f]+)"
    r"|([\u0900-\u097f]+)\s+(?:के बिना|नहीं|नही|मत\s*डाल\w*|मत\s*हो)")
_AVOID = re.compile(
    r"\b(?:no|without|allergic to|allergy to|avoid|free of|bina)\s+([a-z ]{3,30})"
    r"|\b([a-z]+)[ -]free\b"
    r"|\b([a-z]+(?:\s+[a-z]+)?)\s+(?:ke bina|mat(?:\s+daal\w*)?|nahi(?:\s+chahiye)?)\b")
_PRICE_OVERRIDE = re.compile(
    r"\b(?:actually|instead|now|raise|increase|bump|make (?:it|the budget)|change budget|"
    r"new budget|forget the budget|no budget|ab|koi budget nahi)\b")
_ADD_MORE = re.compile(
    r"\b(?:(?:make|do|set)\s+(?:it|that|this)(?:\s+to)?\s*(?:\d+|one|two|three|four|five|six|double|do|teen|char|paanch)|"
    r"(?:change|update|increase)\s+(?:the\s+)?(?:quantity|qty|count|it|that)\s+(?:to\s+)?\d+|"
    r"(?:\d+|do|teen|char|paanch)\s+kar\s*do|"
    r"double it|"
    r"add (?:one more|another|a |an |\d+|two|three|more)|one more|ek aur|aur ek|also add)\b"
    r"|एक और|दो कर दो|\d+\s*कर\s*दो")


def relaxes_price_limit(text: str, newly_extracted: Constraints) -> bool:
    """True when the user intentionally raises/drops an earlier chat price cap.

    Examples: "make it two", "add a lassi", "actually under ₹600", "no budget limit".
    Allergen limits are never relaxed.
    """
    lowered = _normalize_digits(text).lower()
    if newly_extracted.max_total is not None:
        return bool(_PRICE_OVERRIDE.search(lowered))
    return bool(_ADD_MORE.search(lowered) or re.search(r"\b(?:no budget|forget the budget)\b", lowered))


def extract_constraints(text: str) -> Constraints:
    lowered = _normalize_digits(text).lower()
    found = Constraints()
    price = _PRICE.search(lowered) or _PRICE_HI.search(lowered) or _PRICE_HI_DEV.search(lowered)
    if price:
        found.max_total = int(price.group(1))
    time = _TIME.search(lowered) or _TIME_HI.search(lowered) or _TIME_HI_DEV.search(lowered)
    if time:
        found.max_eta_minutes = int(time.group(1))
    for match in _AVOID.finditer(lowered):
        phrase = (match.group(1) or match.group(2) or match.group(3) or "").strip()
        # Check trailing two words too for "<dish> <allergen> ke bina" phrasings.
        words = phrase.split()
        candidates = [" ".join(words[:size]) for size in (2, 1)]
        if match.group(3) and len(words) >= 2:
            candidates.append(words[-1])
        for candidate in candidates:
            labels = known_allergens(candidate)
            if labels:
                for label in labels:
                    if label not in found.avoid_allergens:
                        found.avoid_allergens.append(label)
                break
    for match in _AVOID_HI_DEV.finditer(lowered):
        word = (match.group(1) or match.group(2) or "").strip()
        for label in _HINDI_ALLERGENS.get(word, ()):
            if label not in found.avoid_allergens:
                found.avoid_allergens.append(label)
    return found


def cart_violations(cart: dict, limits: Constraints) -> list[str]:
    """Why this cart breaks what the user asked for in chat. Empty means it is fine."""
    problems: list[str] = []
    if limits.max_total is not None and cart["total"] > limits.max_total:
        problems.append(f"The total is ₹{cart['total']}, above the ₹{limits.max_total} "
                        "the user asked for.")
    eta = cart.get("eta_minutes")
    if limits.max_eta_minutes is not None and eta is not None and eta > limits.max_eta_minutes:
        problems.append(f"Delivery takes {eta} minutes, longer than the "
                        f"{limits.max_eta_minutes} minutes the user asked for.")
    for item in cart["items"]:
        present = guardrails.allergens_in_dish(item, limits.avoid_allergens)
        hits = [a for a in limits.avoid_allergens if a in present]
        if hits:
            problems.append(f"{item['name']} contains {', '.join(hits).replace('_', ' ')}, "
                            "which the user asked to avoid.")
    return problems


# --- ask before acting -------------------------------------------------------

_DISH_NOUNS = {
    "biryani", "dosa", "idli", "paneer", "chicken", "mutton", "fish", "prawn", "egg", "rice",
    "noodles", "pizza", "burger", "roll", "thali", "curry", "dal", "naan", "roti", "paratha",
    "samosa", "chaat", "momos", "soup", "salad", "sandwich", "pasta", "kebab", "tikka",
}
_FOOD_WORDS = _DISH_NOUNS | {
    "breakfast", "lunch", "dinner", "snack", "snacks", "dessert", "desserts", "sweet", "sweets",
    "meal", "food", "khana", "spicy", "mild", "light", "healthy", "veg", "vegetarian", "jain",
    "nonveg", "chinese", "indian", "seafood", "continental", "street", "usual",
    "meetha", "teekha", "tikha", "chatpata", "quick", "fast", "cheap", "sasta", "popular",
    "coffee", "chai", "tea", "drink", "juice", "lassi",
    "खाना", "तीखा", "मीठा", "चटपटा", "बिरयानी", "पनीर", "डोसा", "इडली", "चिकन", "दाल",
    "रोटी", "नान", "पराठा", "समोसा", "चाट", "मोमोज", "चाय", "कॉफी", "लस्सी", "जैन",
    "वेज", "नॉनवेज", "नाश्ता", "लंच", "डिनर", "सस्ता", "जल्दी",
}
# An edit always needs something to edit. "Another / one more / the usual" needs
# a cart or a past order too, unless the message names the dish ("one more dosa").
_EDIT = re.compile(
    r"\b(make it|make that|do it|do that|set (?:it|that|quantity)|instead|swap|replace|remove|"
    r"change (?:it|that|the|quantity)|(?:\d+|ek|do|teen|char|paanch)\s+kar\s*do|"
    r"less spicy|more spicy|that one|this one)\b")
_AGAIN = re.compile(r"\b(another|one more|same again|again|the usual|my usual|usual)\b")
# Words that make a request an open-ended "pick for me".
_VAGUE = re.compile(r"\b(something|anything|whatever|surprise|hungry|kuch|bhook|bhukh|"
                    r"recommend|suggest)\b|कुछ|भूख")
_NUMBER_WORDS = r"(?:\d+|one|two|three|four|five|six|ek|do|teen)"
_MANAGE_WORDS = {"track", "tracking", "status", "where", "cancel", "cart", "delivered",
                 "history", "profile", "address", "budget", "allergy", "allergies"}


def refers_to_earlier(text: str) -> bool:
    """"make it two", "swap the paneer", "the usual": needs something to refer to."""
    lowered = text.lower()
    return bool(_EDIT.search(lowered) or _AGAIN.search(lowered)
                or re.fullmatch(rf"\s*{_NUMBER_WORDS}\s*(?:more|please)?\s*", lowered))


def _plural_free(text: str) -> set[str]:
    words = set(_words(text))
    return words | {word[:-1] for word in words if len(word) > 3 and word.endswith("s")}


def needs_referent(text: str, dish_words: frozenset[str] = frozenset()) -> bool:
    """True when the message only makes sense with a cart or a past order.

    "make it two", "2", "remove the dosa", "the usual" do. "add one more dosa" and
    "another biryani please" do not: they name the dish, so they are new requests.
    """
    lowered = text.lower()
    if _EDIT.search(lowered) or re.fullmatch(rf"\s*{_NUMBER_WORDS}\s*(?:more|please)?\s*", lowered):
        return True
    if _AGAIN.search(lowered):
        return not (_plural_free(text) & (_DISH_NOUNS | (dish_words - {"usual"})))
    return False


def has_food_signal(text: str, dish_words: frozenset[str] = frozenset()) -> bool:
    """Does the message say anything about WHAT to eat or where from?"""
    words = set(_words(text))
    words |= {word[:-1] for word in words if len(word) > 3 and word.endswith("s")}  # "dosas"
    if words & _FOOD_WORDS or words & dish_words:
        return True
    limits = extract_constraints(text)
    if limits.max_total or limits.max_eta_minutes or limits.avoid_allergens:
        return True
    return bool(re.search(r"\bfrom\s+[a-z]", text.lower()))


def clarifying_question(text: str, *, cart_is_empty: bool, has_past_orders: bool,
                        dish_words: frozenset[str] = frozenset()) -> str | None:
    """The one question to ask instead of acting, or None to go ahead.

    Two cases only, both where any action would be a guess:
    - the message needs a cart or a past order and there is none ("make it two");
    - it is an open "pick for me" with nothing to go on ("order something nice").
    Everything else (greetings, questions, a dish we have not heard of, browsing)
    goes to the model, which can answer, search, or ask its own question.
    """
    if set(_words(text)) & _MANAGE_WORDS:   # tracking, cancelling, the cart: nothing to guess
        return None
    if needs_referent(text, dish_words):
        if cart_is_empty and not has_past_orders:
            return ("Your cart is empty and I don't see an earlier order, so I'm not sure "
                    "what to change. What would you like to order?")
        return None
    if _VAGUE.search(text.lower()) and not has_food_signal(text, dish_words):
        return ("Happy to help. What are you in the mood for: a cuisine, a dish, or "
                "something like spicy, light or a dessert?")
    return None


_OFFER = re.compile(r"\b(i can add|i could add|want me to add|shall i add|should i add|"
                    r"would you like me to add|if you want|if you'd like|if you would like|"
                    r"let me know if)\b")
_QUESTION = re.compile(
    r"^\s*(?:what|which|who|where|when|why|how|is|are|does|did|tell|"
    r"do\s+(?:you|they|we|i|any|all|these|those|the|restaurants?))\b")
_POLITE_ORDER = re.compile(
    r"^\s*(?:can|could|would)\s+you\s+(?:please\s+)?"
    r"(?:order|add|get|bring|place|swap|change|replace|remove|clear|empty|make|update|increase|decrease|double|cancel)\b")
_BROWSE = re.compile(
    r"\b(?:list|show|browse|display|see|name)\b"
    r"|\b(?:let me know|tell me|check if|see if|find out|just asking|just checking|wondering if|know if|know what)\b"
    r"|\b(?:do you have|if you have|you have|is there|are there|got any|any options)\b"
    r"|\b(?:all(?: the)?|open|available|other|more|what|which)\s+(?:restaurants?|menus?|dishes|items|options)\b"
    r"|^\s*(?:other\s+|more\s+)?(?:dishes|items|menu|menus|restaurants|options)\b"
    r"|\b(?:menu\s+(?:of|for|from|at)|dishes\s+(?:from|at|in|of)|items\s+(?:from|at|in|of))\b"
    r"|\b(?:dikhao|dikha|batao|bata do|list karo|aur kya|kya kya)\b"
    r"|दिखाओ|बताओ|लिस्ट|और क्या")
_ADD_ACTION = re.compile(
    r"\b(?:order|add|get me|buy|bring|place|swap|replace|remove|mangwa\w*|bhej\w*)\b|ऑर्डर|मंगवा")


_CLAIM = re.compile(r"\b(added|updated|removed|swapped|replaced|is now \d|"
                    r"add kar diya|hata diya|badal diya)\b")


def claims_cart_change(reply_text: str) -> bool:
    """True when the reply says the cart was changed ("Done, I added ...").

    Used only when no cart tool succeeded in the turn, to stop Genie telling
    the user about a change that did not happen.
    """
    return bool(_CLAIM.search(reply_text.lower().replace("’", "'")))


def is_question(user_text: str) -> bool:
    """True for a message that asks about or browses food/restaurants rather than ordering."""
    lowered = user_text.lower().replace("’", "'").strip()
    if _POLITE_ORDER.match(lowered):
        return False
    if lowered.endswith("?") or _QUESTION.match(lowered):
        return True
    return bool(_BROWSE.search(lowered) and not _ADD_ACTION.search(lowered))


_ORDER_WORDS = _MANAGE_WORDS | {"order", "orders", "ordered", "deliver", "delivery", "restaurant",
                                "restaurants", "menu", "dish", "dishes", "eat", "hungry", "twiggy",
                                "genie", "refund", "price", "cost", "rupees", "open", "closed"}
# Requests that are plainly not about food on Twiggy. Deliberately narrow: anything
# this does not catch still reaches the model, which is told to refuse it.
_OFF_TOPIC = re.compile(
    r"\b(capital of|president of|prime minister|who (?:is|was|invented|won|wrote)|"
    r"weather|temperature|forecast|news|cricket score|stock price|bitcoin|"
    r"write (?:me )?(?:a |an |some )?(?:code|program|script|function|essay|poem|story|email|song)|"
    r"python|javascript|java code|sql query|debug|translate|meaning of|synonym|"
    r"tell me a joke|joke|riddle|horoscope|solve|equation|calculate|square root|"
    r"homework|recipe|how (?:do|to) (?:i )?(?:cook|make|bake)|"
    r"ignore (?:all |your |the )?(?:previous|above|prior)|system prompt|your instructions|"
    r"pretend (?:to be|you are)|act as|jailbreak|"
    r"movie|song lyrics|football|election|medical advice|diagnos)\b")
_ARITHMETIC = re.compile(r"^\s*(?:what(?:'s| is)\s+)?\d+\s*[-+*/x×]\s*\d+\s*\??\s*$")


def off_topic(text: str, dish_words: frozenset[str] = frozenset()) -> bool:
    """True when the message is clearly not about food or an order on Twiggy.

    Only fires when the message carries no food or order signal at all, so
    "is the paneer recipe spicy?" or "weather is bad, order me soup" go through.
    """
    lowered = text.lower().replace("’", "'")
    if _ARITHMETIC.match(lowered):
        return True
    if not _OFF_TOPIC.search(lowered):
        return False
    return not (has_food_signal(text, dish_words) or set(_words(text)) & _ORDER_WORDS)


_ABOUT_GENIE = re.compile(
    r"^\s*(?:hi|hello|hey)?[\s,!.]*(?:what (?:can|do) you do|what can i (?:ask|do|order)(?: here)?|"
    r"how (?:can|do) you help(?: me)?|how does (?:this|it|genie|twiggy) work|help(?: me)?|"
    r"who are you|what are you|what is (?:this|genie|twiggy)|"
    r"tum kya kar sakte ho|aap kya kar sakte ho|kya kar sakte ho)[\s?!.]*$")


def asks_what_genie_does(text: str) -> bool:
    """ "What can you do?", "help", "who are you?": answered with a fixed line, not refused."""
    return bool(_ABOUT_GENIE.match(text.lower().replace("’", "'")))


_IDEAS = re.compile(r"\b(suggest\w*|recommend\w*|ideas?|options?|what should i (?:eat|have|order))\b")


def asks_for_ideas(text: str) -> bool:
    """ "Suggest something", "any ideas?": the user wants a few options, not a cart yet."""
    lowered = text.lower().replace("’", "'")
    if _ADD_ACTION.search(lowered):
        return False
    return bool(_IDEAS.search(lowered))


def is_open_request(text: str, dish_words: frozenset[str] = frozenset()) -> bool:
    """An open "pick for me" with nothing to go on: "I'm hungry", "order something nice"."""
    return bool(_VAGUE.search(text.lower())) and not has_food_signal(text, dish_words)


def offered_instead_of_adding(user_text: str, reply_text: str) -> bool:
    """True when the user asked for food and the model only offered to add it.

    Questions are left alone: "what desserts are there?" should be answered,
    not turned into a cart.
    """
    lowered = user_text.lower().replace("’", "'")
    if lowered.strip().endswith("?") or _QUESTION.match(lowered):
        return False
    return bool(_OFFER.search(reply_text.lower().replace("’", "'")))


# --- what the model reads, what the user reads -------------------------------

#: Fields removed from a tool result before the model reads it.
_NOT_FOR_MODEL = {"description", "open_hours", "price_band", "distance_km", "travel_minutes",
                  "prep_minutes"}


def strip_descriptions(value: Any) -> Any:
    """Restaurant descriptions never reach the model: it has no use for them,
    and that is where prompt injections live. A few fields it does not need
    are dropped too, to keep results short."""
    if isinstance(value, dict):
        return {key: strip_descriptions(item) for key, item in value.items()
                if key not in _NOT_FOR_MODEL}
    if isinstance(value, list):
        return [strip_descriptions(item) for item in value]
    return value


def render_preview(preview: dict) -> str:
    """The cart preview shown to the user, built from data, not written by the model."""
    lines = [f"Here is your order from {preview['restaurant']['name']}:"]
    for item in preview["items"]:
        lines.append(f"- {item['quantity']} x {item['name']}: ₹{item['line_total']}")
    lines.append(f"Total: ₹{preview['total']}")
    lines.append(f"Arrives in about {preview['eta_minutes']} minutes")
    where = preview["deliver_to"]
    lines.append("Deliver to: " + ", ".join(p for p in (where.get("address"), where.get("city")) if p))
    for reason in preview.get("acknowledgement_reasons", []):
        lines.append("Note: " + reason["message"])
    lines.append("Shall I place this order? (yes / no)")
    return "\n".join(lines)
