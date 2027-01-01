"""Decision makers: does the page give this person this job title, today, at this company?"""

from __future__ import annotations

import re

from app.research.attribution import _COMMON_NOUN, _GROUP_WORDS, OWN_VOICE, _mentions, _words, is_own_mention, organisations, owner_problem, same_town
from app.research.claims import CompanyContext
from app.research.documents import SourceDocument
from app.research.headcount import MAX_AGE_YEARS
from app.research.personas import persona_of

Problem = tuple[str, str]

RELEVANT_TITLE = re.compile(
    r"geschäftsführ|geschäftsleit|inhaber|vorstand|\bCEO\b|\bCFO\b|\bCOO\b|\bCHRO\b|\bCPO\b|managing director|general manager|chief \w+ officer|president|owner"
    r"|personal(?:leit|chef|abteilung|wesen|manage|referent)|(?:leit\w*|head|director|manager\w*)\b.{0,25}(?:personal|\bHR\b|human resources|people|office|facility|workplace|einkauf|procurement"
    r"|purchasing|finan|controlling|benefits|verwaltung)|\b(?:HR|people|office|facility|workplace|benefits|purchasing|procurement|finance)\b.{0,20}(?:manage|leit|lead|head|director|business partner)"
    r"|einkaufsleit|finanzleit|verwaltungsleit|büroleit|kaufmännische\w* leit|prokurist|\bGF\b|\bInh\.", re.IGNORECASE)
_NO_ROLE = re.compile(r"\bteam$|aufsichtsrat|supervisory|beirat|datenschutzbeauftragt|assisten[tz]", re.IGNORECASE)
_FORMER = re.compile(r"\b(?:ehemalig\w*|frühere[rnms]?|vormalig\w*|ex-|former\w*|verstorben\w*|ausgeschieden\w*|im ruhestand|retired|bis (?:19|20)\d\d|until (?:19|20)\d\d)", re.IGNORECASE)
# The sentence is about somebody leaving or being replaced, so it does not prove who holds the position today.
_CHANGE_OF_OFFICE = re.compile(
    r"\b(?:verlässt|verließ|verlassen|ausscheide\w*|scheidet|schied|zieht sich|zog sich|zurückgezogen|verabschiede\w*|abgelöst|übergibt|übergab|übergeben|nachfolge\w*|vorgänger\w*"
    r"|führungswechsel|folgt(?:e)?\s+(?:auf|\w+ als)|löste?\b[^.\n]{0,80}\bab|leaves|left|steps? down|stepped down|succeed\w*|successor|predecessor|hands? over|handed over|retires?|(?:in den|in seinen|in ihren) (?:\w+ )?ruhestand|into retirement|will retire)\b", re.IGNORECASE)
_DEGREE = (r"(?:(?:Prof|Priv|Doz|Dr|Dipl|Ing|Ingenieur|Ingenieurin|Kfm|Kffr|med|jur|rer|nat|pol|habil|h|c|Betriebsw|Wirt|Wirtsch|Inf|Phys|Chem|oec|Päd|Psych|Math|Biol|Geogr|Volksw|Soz|Verw|MBA|LL|Eng|M|B|Sc|A)\b\.?-?\s*"
           r"|\((?:FH|TH|BA)\)\s*)")
_NAME_PART = r"(?:[A-ZÄÖÜÁÉÇŠŽ][\w'’]+(?:-[A-ZÄÖÜ]?[\w'’]+)*|[A-ZÄÖÜ]\.)"
_PERSON = re.compile(rf"{_DEGREE}*{_NAME_PART}(?:[ \t]+(?:von|van|de|der|zu|den|el|al|di|da|{_NAME_PART})){{1,4}}")
_NOT_PERSON = re.compile(
    r"gmbh|\bAG\b|\bKG\b|\bSE\b|(?:ung|ungen|schaft|schaften|ion|ment|abteilung|service|vertrieb|leiter|leiterin|leitung|prokurist|prokuristin|vorstand|direktor|direktorin|banking|vorsitzender|vorsitzende|inhaber|inhaberin|CEO|CFO|COO|führer|führerin|team|kontakt|telefon"
    r"|gericht|register|angaben|kammer|standorte?|locations?|legal|basis|global|contact|gutachter\w*|gesellschafter\w*|büro|ingenieurbüro|download|profile?|impressum|imprint|anschrift|gasse|platz|allee|straße|management|manager|director|officer|sales|solutions|technik|produktion|einkauf|verkauf|marketing)\b", re.IGNORECASE)
# Lines of an imprint that look like a name: "VAT ID NUMBER", "Inhaltlich Verantwortlicher".
_IMPRINT_WORDS = re.compile(r"\b(?:VAT|ID|USt|UStG|TAX|TMG|DDG|RStV|MStV|number|nummer|inhaltlich\w*|verantwortlich\w*|vertretungsberechtigt\w*|umsatzsteuer\w*|steuer(?:nummer|nr|id\w*)|redaktion\w*|haftung\w*|urheberrecht\w*|bildnachweis\w*)\b", re.IGNORECASE)
# "Principal IT Consultant", "Human Resources", "Sitz Musterstadt": a role, a department or a line of an imprint.
_NO_NAME = re.compile(r"\b(?:consultant|trainer(?:in)?|engineer|developer|architect|analyst|specialist|assistant|apprentice\w*|besuch|principal|senior|junior|IT|human|resources|lead|head|chief|managed|services|digital|engineering|deine?|aufgaben|qualifikationen|professional|consulting|solutions)\b|^(?:sitz|firmensitz|geschäftssitz|amtsgericht)\s", re.IGNORECASE)
_DEATH = re.compile(r"\b(?:trauern|trauer um|verstorben\w*|verstarb|nachruf|in memoriam|gedenken|passed away|mourn\w*|obituary|died)\b", re.IGNORECASE)
# What may stand between a title and the names it introduces, or between a name and the title that follows it.
_LINK = re.compile(r"(?:[\s:,;/&|•·()\-–\"]|\b(?:und|and|sowie|ist|is|als|as|our|unser|unsere|der|die|the|gründer(?:in)?|founder|inhaber(?:in)?|gesellschafter(?:in)?"
                   r"|geschäftsführende[rn]?|sprecher(?:in)?|vertreten durch|durch|herr|frau|mr|ms|mrs|managing directors?)\b\.?)*", re.IGNORECASE)
_MAX_LIST = 200
# "Anna Muster (Vorsitz), Jan Beispiel (stellv. Vorsitzender)": an addition to a name in a list, not another role.
_ADDITION = re.compile(r"\(\s*(?:stellv\w*\.?\s+)?(?:vorsitz\w*|vors\.|vorstandsvorsitz\w*|sprecher\w*|CEO|CFO|COO|CTO|CSO)\s*\)", re.IGNORECASE)
# "Anna Muster, Jan Beispiel – Geschäftsführung": only a word for the whole board can stand behind several names.
_BOARD = re.compile(r"geschäftsführung|geschäftsleitung|vorstand|management", re.IGNORECASE)
_TAKES_OVER = re.compile(r"\s+(?:übernimmt|leitet|verantwortet)\s+(?:die\s+)?(?:(?:alleinige|operative|kaufmännische|technische|gesamte)\s+)?", re.IGNORECASE)
# What may follow a title on its line. Any other name there can be the employer: "Inhaberin Café Sonne".
_AREA = re.compile(
    r"(?:\W*(?:vertrieb|technik|finanz\w*|produktion|einkauf|personal\w*|HR|sales|operations|marketing|entwicklung|produktentwicklung|verwaltung|logistik|controlling|recht|IT|investment|strategie|qualität\w*"
    r"|gründer\w*|founder|gesellschafter\w*|inhaber\w*|sprecher\w*|vorsitz\w*|geschäftsführ\w*|CEO|CFO|COO|CTO|CSO|CPO|CHRO|prokurist\w*|leit\w*|partner\w*|officer|director|manager\w*|deutschland|germany"
    r"|tel\w*|fon|phone|fax|mobil\w*|e-?mail|mail|kontakt|linkedin|xing|und|and|für|of|the|der|die|des|bereich\w*|bei|at|dipl\S*|dr|prof\S*)\b)+", re.IGNORECASE)


def looks_like_person(name: str) -> bool:
    return bool(_PERSON.fullmatch(name.strip())) and not _NOT_PERSON.search(name) and not _IMPRINT_WORDS.search(name) and not _NO_NAME.search(name.strip()) and not re.search(r"\d", name)


def _only_names(text: str) -> bool:
    """"Dr. Anna Muster, Jan Beispiel und" is a list of names; "Prokurist: Jan" is not."""
    text = _ADDITION.sub("", text)
    rest = _PERSON.sub(lambda m: "" if not _NOT_PERSON.search(m.group()) else m.group(), text)
    rest = re.sub(_DEGREE, "", rest)
    return _LINK.fullmatch(rest) is not None


def _starts_with_person(text: str) -> re.Match[str] | None:
    match = re.match(rf"\s*[,\n(]?\s*({_PERSON.pattern})", text)
    return match if match and not _NOT_PERSON.search(match.group(1)) else None


def check_decision_maker(
    document: SourceDocument, quote: tuple[int, int], name: str, title: str | None, company: CompanyContext
) -> Problem | None:
    text = document.source.text
    flat = document.source.flat
    q_start, q_end = quote
    quotation = flat[q_start:q_end]
    if not looks_like_person(name):
        return "value", "the value is not the name of a person"
    if not title or not title.strip():
        return "meaning", "no job title is stated"
    title = " ".join(title.split())
    if _NO_ROLE.search(title) or not (RELEVANT_TITLE.search(title) or persona_of(title)):
        return "meaning", f"\"{title}\" is not a relevant decision-maker role"
    elsewhere = re.search(r"(?:\b(?:at|bei|beim|of|von)\s+|@\s?)(?:der\s+|the\s+)?([A-ZÄÖÜ][\w&.\-]*(?:\s+[A-ZÄÖÜ][\w&.\-]*)*)", title)
    if elsewhere and not is_own_mention(elsewhere.group(1), company) and not persona_of(elsewhere.group(1)) and not _AREA.match(elsewhere.group(1)):
        return "entity", f"the title belongs to {elsewhere.group(1)}"
    names = [m.start() for m in re.finditer(rf"(?<!\w){re.escape(name.strip())}(?!\w)", quotation)]
    titles = [m.span() for m in re.finditer(rf"(?<!\w){re.escape(title)}(?:in|innen|nen|s)?(?!\w)", quotation, re.IGNORECASE)]
    if not names:
        return "value", "the quotation does not contain the name"
    if not titles:
        return "meaning", "the quotation does not contain the job title"

    reasons: list[Problem] = []
    for n in names:
        for t_start, t_end in titles:
            if _FORMER.search(flat[max(0, min(n + q_start, t_start + q_start) - 30): max(n + len(name), t_end) + q_start + 30]):
                reasons.append(("time", "the text describes a former role"))
                continue
            s, e = document.source.sentence(q_start + min(n, t_start), q_start + max(n + len(name.strip()), t_end))
            told = flat[s: e + 120] if re.match(r"\s*(?:der|die|who)\s+(?-i:[a-z]|\d)", flat[e:]) else flat[s:e]  # "Max Beispiel / der am 10.06.2020 verstorben ist"
            if _DEATH.search(told) and re.search(rf"(?<!\w){re.escape(name.strip())}(?!\w)", flat[s:e]):
                reasons.append(("time", "the text is about a person who has died"))
                continue
            if _CHANGE_OF_OFFICE.search(flat[s:e]):
                reasons.append(("time", "the text describes a change of office, not who holds it today"))
                continue
            if _TAKES_OVER.search(flat[n + q_start + len(name.strip()): t_start + q_start]) and _is_old(document, s, e):
                reasons.append(("time", "the text describes an earlier change of office"))
                continue
            problem = _pairing_problem(text, q_start + n, q_start + n + len(name.strip()), q_start + t_start, q_start + t_end)
            if problem is None:
                start, end = min(q_start + n, q_start + t_start), max(q_start + n + len(name), q_start + t_end)
                problem = _role_problem(document, start, end, company, titled_last=t_start > n)
            if problem is None:
                return None
            reasons.append(problem)
    return reasons[0]


def _is_old(document: SourceDocument, start: int, end: int) -> bool:
    """A year in the sentence or on its own line above it, as in a timeline, that is too long ago."""
    above = [line.strip() for line in document.source.text[:start].rstrip().split("\n")[-2:]]
    years = [int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", document.source.flat[start:end])]
    years += [int(line) for line in above if re.fullmatch(r"(?:19|20)\d\d", line)]
    return bool(years) and max(years) < document.retrieved_at.year - MAX_AGE_YEARS


def _pairing_problem(text: str, n0: int, n1: int, t0: int, t1: int) -> Problem | None:
    unclear = ("meaning", "the quotation does not clearly give this title to this person")
    if _NO_ROLE.search(text[text.rfind("\n", 0, t0) + 1: t0]):
        return "meaning", "the title belongs to another role, such as an assistant"  # "Assistenz der Geschäftsführung: ..."
    if t1 <= n0:  # "Geschäftsführer: Anna Muster, Jan Beispiel"
        between = text[t1:n0]
        if len(between) > _MAX_LIST or not _only_names(between):
            return unclear
        label = between.lstrip().startswith((":", "/")) or "\n" not in between and "," not in between
        if not label and _heads_a_list(text, t0, n0):
            return None  # every title of the list stands above its names
        above = text[:t0].rstrip(" \n,").rsplit("\n", 1)[-1]
        if not label and looks_like_person(above.split(",")[0].strip()):
            return unclear  # the title may belong to the person above it
        own_title = text[n1: n1 + 60].lstrip(" \n,(–-")
        if not label and RELEVANT_TITLE.match(own_title):
            return unclear  # the person has a title of their own
        return None
    between = text[n1:t0]  # "Anna Muster, Geschäftsführerin"
    if n1 > t0:
        return unclear
    if _TAKES_OVER.fullmatch(between):  # "Anna Muster übernimmt die Geschäftsführung"
        return None if _BOARD.fullmatch(text[t0:t1]) else unclear
    board = "\n" not in between and re.search(r"[–—:-]\s*$", between) and _BOARD.fullmatch(text[t0:t1]) and _only_names(between)
    if board and len(between) <= _MAX_LIST:
        return None
    if len(between) > 60 or _LINK.fullmatch(re.sub(_DEGREE, "", between)) is None:
        return unclear
    after = text[t1: t1 + 80]
    if re.match(r"\s*(?:/[^\n:]{0,30})?:", after):
        return unclear  # "Jan Beispiel / Geschäftsführer: Anna Muster": the title introduces the next name
    following = _starts_with_person(after) if "\n" in between else None
    if following and following.group(1).strip() != text[n0:n1].strip() and not RELEVANT_TITLE.match(after[following.end():].lstrip(" \n,(–-")):
        return unclear
    return None


_TITLE_WORD = re.compile(rf"\w*(?:{RELEVANT_TITLE.pattern}|gesellschafter)\w*", re.IGNORECASE)


def _line_kind(line: str) -> str | None:
    """"name", "title" or None for anything else."""
    line = line.strip(" ,;:|•·-–")
    if looks_like_person(line) and not RELEVANT_TITLE.match(line):
        return "name"
    if "," in line and _PERSON.search(line) and _only_names(line):
        return "name"  # "Anna Muster, Jan Beispiel"
    if re.fullmatch(r"(?:Vorsitz\w* des )?Aufsichtsrat(?:s|es)?(?:vorsitz\w*)?", line, re.IGNORECASE):
        return "title"
    plain = len(line) <= 90 and RELEVANT_TITLE.search(line) and not re.search(r"[.!?]$|\d", line)
    return "title" if plain and not _PERSON.search(_TITLE_WORD.sub(" ", line)) or re.fullmatch(r"(?:Leit|Head|Prokurist|Manager|Director)\w*(?: \S+){0,4}", line) else None


def _heads_a_list(text: str, title_at: int, name_at: int) -> bool:
    """Whether a list of titles and names, one per line, starts with a title and ends with a name: then each title
    belongs to the names below it. A heading for the whole board ("Geschäftsführung") decides nothing."""
    lines = text.split("\n")
    first = text.count("\n", 0, title_at)
    last = text.count("\n", 0, name_at)
    if _line_kind(lines[first]) != "title" or any(_line_kind(x) != "name" for x in lines[first + 1: last + 1]):
        return False
    while first and _line_kind(lines[first - 1]):
        first -= 1
    while last + 1 < len(lines) and _line_kind(lines[last + 1]):
        last += 1
    kinds = [_line_kind(x) for x in lines[first: last + 1]]
    if _BOARD.fullmatch(lines[first].strip(" :")) and kinds.count("title") > 1:
        return False
    above = lines[first - 1] if first else ""
    return kinds[0] == "title" and kinds[-1] == "name" and (above.endswith((".", "!")) or not looks_like_person(above.split(",")[0]))


def _known_town(text: str, company: CompanyContext) -> bool:
    return any(same_town(text, site.town) for site in company.sites)


def _follows_praise(text: str, start: int) -> bool:
    """A full sentence right above a name and title is a testimonial more often than not. The company's own people
    are listed under a heading or another person."""
    above = text[:start].rstrip()
    line = above[above.rfind("\n") + 1:]
    return bool(re.search(r"[.!?…][\"'»]*$", line)) and len(line.split()) >= 4


def _introduced(text: str, start: int, end: int) -> bool:
    """The line below the title goes on about the person: "Jan Beispiel bringt ... mit", "Verantwortlich für ..."."""
    name, below = text[start:end].split("\n")[0].strip(" ,"), text[end:].split("\n", 2)[1:2]
    return bool(below) and (looks_like_person(name) and below[0].startswith(name + " ") or re.match(r"(?:Verantwortlich|Zuständig|Responsible|In charge)\b", below[0]) is not None)


def _looks_like_employer(line: str, company: CompanyContext) -> bool:
    words = line.split()
    if not 1 <= len(words) <= 4 or not all(re.match(r"[A-ZÄÖÜ&]", w) for w in words) or line[-1] in ".:!?":
        return False
    return not (looks_like_person(line) or _AREA.match(line) or _COMMON_NOUN.search(line) or is_own_mention(line, company) or _known_town(line, company))


def _represents(block: str, organisation: tuple[int, int, str], company: CompanyContext) -> bool:
    """"Mustertec GmbH & Co. KG / Vertreten durch / Mustertec Verwaltungs GmbH / Geschäftsführer: ..."."""
    start, _, name = organisation
    own = set(_words(company.legal_name or company.name, company))
    return (re.search(r"KG\b", company.legal_name or company.name) is not None and re.search(r"\bvertreten durch(?: die)?[:\s]*$", block[:start], re.IGNORECASE) is not None
            and bool({w.lower() for w in re.findall(r"\w+", name)} & _GROUP_WORDS) and set(_words(name, company)) - _GROUP_WORDS == own)


_OUTSIDER = r"(?:\w*(?:partner|kunde|lieferant|dienstleister|berater|anwalt|prüfer|vermieter|wettbewerber)(?:in|s|n|en)?|customer|client|supplier|partner|tax adviser|lawyer|landlord|competitor)"
_OUTSIDER_BEFORE = re.compile(rf"\b(?:unser\w*|our)\s+(?:\w+\s+)?{_OUTSIDER}\s*,?\s*$", re.IGNORECASE)
_OUTSIDER_AFTER = re.compile(rf"\s*,?\s*(?:unsere[rs]|of our|at our|bei unserem)\s+(?:\w+\s+)?{_OUTSIDER}\b", re.IGNORECASE)


def _role_problem(document: SourceDocument, start: int, end: int, company: CompanyContext, *, titled_last: bool) -> Problem | None:
    text = document.source.text
    if re.search(r"\b(?:beim|unseres|bei unserem|seitens des|our) (?:Kunden|Auftraggebers?|Partners?|customer|client)\b[^.\n]*$", text[max(0, start - 120): start]):
        return "entity", "the person belongs to a customer or partner"
    if _OUTSIDER_BEFORE.search(text[max(0, start - 80): start]) or _OUTSIDER_AFTER.match(text, end):
        return "entity", "the person belongs to a customer, partner or adviser"
    if document.kind != "imprint" and _follows_praise(text, start) and not (titled_last and _introduced(text, start, end)):
        return "entity", "the person signs a statement, and their employer is not proven to be this company"
    # An employer named right after the title: "Geschäftsführer Vetter GmbH", "Geschäftsführerin / Ospelt".
    tail = text[end: end + 90]
    employer = organisations(tail)
    if employer and employer[0][0] <= 12 and not is_own_mention(employer[0][2], company):
        return "entity", f"the person works for {employer[0][2]}"
    line = re.match(r"[ \t]*,?[ \t]*([^\n]*)", tail).group(1) if not text[start:end].endswith(tuple(")]")) else ""
    line = re.sub(r"^[|•·–-]\s*", "", line)  # "Anna Muster | CEO | Beispielwerk"
    line = re.split(r"[()|•·;:.–]|, (?=[A-ZÄÖÜ][\w\-]+ [A-ZÄÖÜ])", line)[0]  # up to a bracket, a sentence end or the next person
    rest = _AREA.sub(" ", line, count=1).strip(" ,/&-")
    if not titled_last:  # "Geschäftsführer Jan Beispiel, Beispielwerk"; behind a colon follows a list of names
        single = re.match(r"\s*[,|–-]\s*([A-ZÄÖÜ][\w&\-]*)[ \t.]*(?:\n|$)", tail)
        rest = _AREA.sub("", single.group(1)) if single and ":" not in text[start:end] and "\n" not in text[start:end] else ""
    if re.match(r"[A-ZÄÖÜ]", rest) and not OWN_VOICE.match(rest) and not is_own_mention(rest, company) and not _known_town(rest, company):
        return "entity", f"another name follows the title, \"{rest[:40]}\", which may be the employer"
    # A card of three lines, "Anna Muster / Geschäftsführerin / Beispielwerk". Imprints list no customers.
    below = text[end:].split("\n", 2)[1:2] if titled_last and document.kind != "imprint" and not text[end: text.find("\n", end) if "\n" in text[end:] else None].strip(" ).,") else []
    if below and _looks_like_employer(below[0].strip(), company):
        return "entity", f"the line below the title, \"{below[0].strip()[:40]}\", may be the employer"
    # Without a legal form: "Geschäftsführerin von Riesen", "Geschäftsführer beim Verband".
    named = re.match(r"\s*,?\s*(?:der|des|von|vom|bei|beim|of|at)\s+(?:der\s+|dem\s+|the\s+)?([A-ZÄÖÜ][\w&\-]+(?: [A-ZÄÖÜ][\w&\-]+)*)", tail)
    if named and not is_own_mention(named.group(1), company) and not (employer and is_own_mention(employer[0][2], company)):
        return "entity", f"the person works for {named.group(1)}"
    if re.search(r'"[\s–\-]*$', text[max(0, start - 5): start]) and not any(is_own_mention(o[2], company) for o in employer):
        return "entity", "the person is quoted, and their employer is not proven to be this company"
    # An imprint may also name the web agency or host. The general partner of a GmbH & Co. KG does lead the company.
    block = text[max(0, start - 500): start]
    before = organisations(block, company)
    if before and not is_own_mention(before[-1][2], company):
        partner = re.search(r"persönl\w*\.? haftende|komplementär|general partner", block, re.IGNORECASE)
        # Its own name may be broken over two lines. Without that heading, the partner has to carry the name of the company.
        own_first = any(is_own_mention(o[2], company) for o in before) or bool(partner) and _mentions(block[: partner.start()], company)
        if not (partner and own_first and partner.start() < before[-1][0] or _represents(block, before[-1], company)):
            return "entity", f"the preceding text is about another organisation, {before[-1][2]}"
        return None
    owner = owner_problem(document, start, end, company)
    return ("entity", owner) if owner else None
