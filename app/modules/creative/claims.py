"""What a creative may not say. The same rules check a text of the model and a prepared one."""

from __future__ import annotations

import re

from app.modules.creative.config import CreativeConfig

_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
_TIME = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
_COMMON = (
    (r"\b(?:GmbH|AG|SE|KG|e\. ?V\.|Ltd|Inc|LLC|Corp\.?|Corporation|PLC|LLP)(?=\W|$)", "names a company"),
    (r"https?://|www\.|@", "contains an address"),
)
# Each pattern with the reason shown to the user. German uses stems, because it inflects and compounds.
_GERMAN = (
    (r"kostenlos|kostenfrei|gratis|umsonst|geschenkt|\brabatt|gutschein|\bgünstig|\bbillig|\bspar(?:en|t|sam)|ersparnis|preiswert", "claims a price advantage"),
    (r"(?<!an)(?<!aus)steuer|absetzbar|sachbezug", "makes a tax statement"),
    (r"\bbio\b|bio-|regional|saisonal|\bvegan|vegetari|gesund|abnehm|diät|immun|nachhaltig|klimaneutral|zertifi|\bsiegel|hausgemacht|handgemacht|sternek", "claims a quality that is not confirmed"),
    (r"(?:null|keine?|ohne)\s+wartezeit|fest(?:er|e|en)?\s+preis|garant|\bimmer pünktlich|pünktlich|zuverlässig|innerhalb von|in nur \d|ohne vertrag|kündbar|mindestbestell|sofort|versteckt|zusatzkosten|abrechnung|\brechnung|rund um die uhr", "promises a service that is not confirmed"),
    (r"bestellung\w*\s+kostet|(?:pro|je) bestellung", "states a price per order, the price is per dish"),
    (r"(?:für )?jeden geschmack", "promises a choice that is not confirmed"),
    (r"\bbeste[rns]?\b|nummer eins|\bnr\.? ?1\b|marktführ|testsieger|einzigartig|unschlagbar|beliebtest", "claims to be the best"),
    (r"kund(?:en|innen)[^.?!]{0,30}\b(?:sagen|lieben|berichten|empfehlen|vertrauen|zufrieden)|bewertung|rezension|sterne\b|★|empfohlen von|zitat|testimonial", "sounds like a review or a customer statement"),
    (r"studie|umfrage|statistik|prozent|%|nachweislich|bewiesen|produktiver|produktivität|krankenstand|fluktuation|mitarbeiterbindung|budgetkontrolle", "claims a statistic or an effect"),
    (r"\bplanbar|kostenkontrolle|(?:kosten|ausgaben|budget)\w*[^.?!]{0,20}\b(?:im griff|unter kontrolle)|\bkontrollier\w*[^.?!]{0,30}(?:kosten|ausgaben|budget)"
     r"|\b(?:förder|stärk|steiger|verbesser|erhöh)(?:e|t|n|en)\b|mühelos|reibungslos|stressfrei|(?:ohne|null|kein(?:en)?) (?:aufwand|stress)"
     r"|(?:bringt|schweißt)[^.?!]{0,30}\bzusammen", "claims an effect"),
)
_ENGLISH = (
    (r"\bfree\b|complimentary|discount|voucher|\bcheap|\bsav(?:e|es|ing|ings)\b|affordable|bargain|low price", "claims a price advantage"),
    (r"\btax|deductible|benefit in kind", "makes a tax statement"),
    (r"\borganic|regional|seasonal|\blocal(?:ly)?\b|\bvegan|vegetarian|\bhealth|diet|immun|sustainab|climate|certifi|home-?made|hand-?made|michelin", "claims a quality that is not confirmed"),
    (r"(?:zero|no|without)\s+(?:wait|waiting)|\bfixed (?:\w+ )?pric|\bpromis|deliver(?:y|ed)?\s+(?:by|before|within)|guarant|on time|punctual|reliabl|within \d|no contract|cancel any|minimum order|instant|immediately|hidden|extra cost|invoice|billing|around the clock|24/7", "promises a service that is not confirmed"),
    (r"(?:per|each|every) order\b", "states a price per order, the price is per dish"),
    (r"every taste", "promises a choice that is not confirmed"),
    (r"\bbest\b|number one|\bno\.? ?1\b|market lead|\bleading\b|award|\bunique|unbeatable|most popular", "claims to be the best"),
    (r"customers?[^.?!]{0,30}\b(?:say|says|love|report|recommend|trust|happy|satisfied)|\breview|rating|\bstars?\b|★|recommended by|trusted by|used by|chosen by|testimonial", "sounds like a review or a customer statement"),
    (r"\bstudy|\bstudies|survey|statistic|per ?cent|%|\bproven|productiv|sick leave|turnover|retention|budget control", "claims a statistic or an effect"),
    (r"\b(?:control|manag|cut|reduc|lower)\w*[^.?!]{0,30}\b(?:spend(?:ing)?|costs?|budgets?|expenses?)\b|\b(?:cost|spend(?:ing)?) control"
     r"|predictab\w*[^.?!]{0,20}\b(?:costs?|spend(?:ing)?|budget\w*|pric\w*)|\b(?:costs?|spend(?:ing)?|budgets?) predictab"
     r"|\b(?:zero|no|without) (?:the |any )?(?:hassle|effort|stress)|hassle-free|stress-free|effortless|\bend (?:the|your) [^.?!]{0,15}debate"
     r"|\b(?:bring|brings|bringing)\b[^.?!]{0,25}\btogether|\b(?:boost|improv|increas|strengthen|foster|enhanc|streamlin)\w*", "claims an effect"),
)
_FORBIDDEN = {language: tuple((re.compile(pattern, re.IGNORECASE), reason) for pattern, reason in (*rules, *_COMMON))
              for language, rules in (("de", _GERMAN), ("en", _ENGLISH))}
_QUOTE = re.compile(r"[„“”\"«»]")


def allowed_numbers(config: CreativeConfig) -> set[str]:
    return {number for fact in config.facts for number in _NUMBER.findall(f"{fact.title} {fact.text}")}


def claim_problems(text: str, config: CreativeConfig) -> list[str]:
    """Reasons why this text may not appear in a creative. Empty if it is fine."""
    problems = [f"{reason}: '{match.group(0)}'" for pattern, reason in _FORBIDDEN[config.language] if (match := pattern.search(text))]
    if _QUOTE.search(text):
        problems.append("contains a quotation, which looks like a customer statement")
    # A time of day belongs to a scene and says nothing about the offer.
    unknown = set(_NUMBER.findall(_TIME.sub("", text))) - allowed_numbers(config)
    problems += [f"contains a number that is no offer fact: '{number}'" for number in sorted(unknown)]
    return problems
