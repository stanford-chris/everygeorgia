#!/usr/bin/env python3
"""
clips.py -- one clipping from any lane: the image, the citation pieces and
the alt text, through the same gates.

    clip("nameplate", lccn, date, ed)             -> nameplate_crop.clip()
    clip("headline",  lccn, date, ed)             the topmost display item
                                                   below the nameplate, with
                                                   its deck; words by model
    clip("ad",        lccn, date, ed)             the largest rule-closed item
                                                   whose own words sell
                                                   something; words by OCR,
                                                   by model when the OCR is
                                                   too poor to quote
    clip("market",    lccn, date, ed, seq, phrase) the column cell holding a
                                                   searched-for phrase; words
                                                   by OCR

Every lane returns the same dict nameplate_crop.clip() does, plus `lane`,
`words` (the text a reader is promised), `generated` (True when a model
wrote `words`, so the alt carries transcribe.PREFIX) and `seq`. Every lane
raises nameplate_crop.Refused when there is nothing to show, and returns a
REVIEW verdict as a result with `postable` False, exactly as the nameplate
lane does: a caller that treats "not PASS" as "error" throws away the
distinction gates.py is built on.

⚠️ THREE VOCABULARY PASSES, NOT TWO. gates.py reads the OCR of the crop and
of the page. For display type the OCR is the text it cannot read, so the
words a model transcribes are scored a third time and refuse the crop if
they carry the prefixes. That pass is what the nameplate lane's ink-edge gate
exists to stand in for, and here it is direct.

⚠️ Legibility is a gate, not a preference. An alt promising "the actual
words" and delivering 'jgF EXPRESS AND f' is worse than no post. OCR words
are quoted only when LEGIBLE of the tokens look like words; below that the
advertisement lane asks the model, and the market lane refuses (a price
table the OCR cannot read is not one a model reads better).
"""
import re

import gates
import ghn_api
import items
import nameplate
import nameplate_crop as npc
import rules
import transcribe
from crop_frequency import NEGRO_PREFIXES, SUBJECT_PREFIXES, norm, score

CROP_WIDTH = 1200
LEGIBLE = 0.80           # share of OCR tokens that look like words (0.72 let
                         # "seven dsvs the longest nine In or" through)
MIN_TOKENS = 6
AD_MARKERS = 3           # distinct advertising markers an item needs
MIN_AD_FRAC = 0.02       # an advertisement smaller than this of the page
                         # area is a classified line, not a display ad
MAX_ALT_WORDS = 1500

# ⚠️ Shape, never genre, as everywhere here: these are the words an
# advertisement is made of, and three distinct ones in one rule-closed item
# of display type is an advertisement on every page looked at on
# 11 September 2026, while no headline with its deck reached two.
AD_WORDS = ("sale", "sold", "sell", "sells", "selling", "buy", "price", "prices",
            "cheap", "cheapest", "druggist", "druggists", "dealer", "dealers",
            "guaranteed", "cure", "cures", "cured", "remedy", "manufactured",
            "manufacturers", "wholesale", "retail", "goods", "groceries", "wanted",
            "apply", "agent", "agents", "bros", "warranted", "trial", "bottle",
            "bottles", "store", "stock", "bargain", "bargains", "millinery",
            "clothing", "hardware", "furniture", "pills", "liver", "tonic",
            "offerings", "merchant", "merchants", "advertisement", "advertisements",
            "customers", "trade", "shoes", "hats", "dry", "orders", "terms")
# ⚠️ One of these alone makes a headline or an article an advertisement:
# "GROVER GRAHAM DYSPEPSIA REMEDY" and "A MERRY CHRISTMAS WITHOUT A BOX OF
# Huyler's CANDIES" both reached the feed preview on 11 September 2026 with
# fewer than the general markers a story could carry innocently.
STRONG_AD = ("remedy", "remedies", "cure", "cures", "druggist", "druggists", "pills",
             "tonic", "dyspepsia", "candies", "candy", "cigars", "tobacco", "whiskey",
             "whiskies", "sarsaparilla", "bargain", "bargains", "millinery", "castoria",
             "liniment", "bitters", "ointment", "cordial", "dealers", "wholesale")
PRICE_RE = re.compile(r"\$\d|\b\d+[\s-]?c(?:ts|ents?)?\b|¢")   # "25-cent", "cents", "cts"
MARKET_PHRASES = ("cotton market", "market report", "prices current",
                  "produce market", "local market", "wholesale prices")
# ⚠️ Genre-specific, as reference_ghn_lane_findings requires: "sarsaparilla"
# appears only in an advertisement (93,910 pages). Each phrase below was
# chosen for having no other life in a newspaper.
AD_PHRASES = ("sarsaparilla", "for sale by all druggists", "dry goods and notions",
              "sewing machines", "guaranteed to cure", "castoria", "liver pills",
              "wholesale and retail dealers", "buggies and wagons", "pianos and organs",
              "clothing and hats", "boots and shoes", "millinery goods")
# ⚠️ The cartoon lane's search seed, 12 September 2026: the credit line a
# syndicated strip or cartoon carries in set type, which the OCR reads where
# it cannot read the drawing. Shape, never genre, as everywhere: a syndicate
# line sits under a feature column and a serial as readily as under a strip,
# so the hit only says which PAGE to look at; pictures.py's detector and the
# model's kind still decide. Measured on the corpus: none of these appears on
# any page before 1905, and together they mark 11,470 pages in 1915-1919.
CARTOON_PHRASES = ("International Feature Service", "Newspaper Feature Service",
                   "Registered U. S. Patent Office")
CARTOON_SEARCH_FROM = "1900-01-01"
# ⚠️ The classified lane's search seed, 20 September 2026, his ask on seeing
# the WANTS column beside the Brunswick News strip ("if there's a way to
# capture what's in the screenshot reliably, that's also a good vein"). Item
# phrases, never the department's own head: "WANTS", "WANT ADS" and the
# "one cent a word" rate line are display type the OCR did not read on that
# very page, while the items under them read at 79-92 percent. Each phrase
# below has no other life in a newspaper, and together they reach both the
# 1910s department (20,342 pages say "light housekeeping" in that decade)
# and the 19th-century notice ("apply at this office", 6,455 pages in the
# 1870s; "strayed or stolen", 1,183). Measured by decade in the session log.
CLASSIFIED_PHRASES = ("light housekeeping", "furnished rooms", "situation wanted",
                      "strayed or stolen", "apply at this office", "liberal reward")
# The words a classified item may open with, before its dash: "FOR SALE—",
# "LOST—", "ROOM—", "STRAYED OR STOLEN—", "WANTED—". A row opening with
# one to three of these and a dash is a classified item; a wire brief
# opens the same way with a CITY ("WASHINGTON—The"), which is why the
# lead is judged against a list and not by its shape alone.
CLASSIFIED_LEADS = frozenset("""
    for to or and sale rent let lease exchange trade wanted want lost found strayed stolen
    stray estray taken up room rooms board boarders boarding house houses home homes
    cottage cottages apartment apartments flat flats furnished unfurnished help
    situation situations position positions male female money loan loans land lands
    farm farms lot lots acres horse horses mule mules cow cows cattle hog hogs
    chickens eggs dog dogs seed hay wood coal automobile automobiles auto car cars
    piano typewriter furniture bargain bargains offer offered cheap free reward
    """.split())
CLASSIFIED_LEAD_RE = re.compile(
    r"^((?:[A-Za-z][A-Za-z.\']*\s+){0,3}[A-Za-z][A-Za-z.\']*)[.,:]?\s?([—–-]*)\s*(?=[A-Z0-9\$“\"])")
# A neighbouring item's lead, once the seed's own has passed the list: three
# or more capitals, then a dash within a few characters. The OCR reads the
# lead in display capitals worst of all ("FOR SAJ E—Nice fat fryers"), and
# an item that is rule-bound to a proven classified is not a wire brief.
CLASSIFIED_LOOSE_RE = re.compile(r"^[A-Z][A-Z .\']{1,20}[—–-]")
# The OCR reads a column rule's fragment as a one-letter token at the head
# of a row ("i ROOM—Large cool room", Brunswick 1927); stripped before the
# lead is judged. Never a digit or a capital, which can be real.
ROW_NOISE_RE = re.compile(r"^(?:[a-z|!¡;:,.'\"]\s+)+")
# ⚠️ A reward notice is where the classified lane meets what the page gate
# exists for. The first decade sample (20 September 2026) passed the Oconee
# Enterprise of 14 December 1880 as CLEAN: "$25 Reward... for the arrest and
# apprehension of one George Parks, col., who is under bond... charged with
# adultry, and has fled from justice. Description. He is of a rather
# 'ginger-cake' color..." -- a wanted notice for a Black man in the period's
# language, which the crop_frequency prefixes do not carry because "col." is
# an abbreviation. Any of these words in the block is REVIEW: a person
# decides, this is not a rejection (gates.py's rule).
CLASSIFIED_REVIEW = ("arrest", "arrested", "apprehension", "apprehended", "fugitive",
                     "escaped", "runaway", "jail", "sheriff", "convict", "convicted",
                     "chain gang", "col.", "mulatto", "description")
CLASSIFIED_REVIEW_RE = re.compile(          # "mouse colored" is a cat (Rome, 1895)
    r"\bcolou?red (man|woman|boy|girl|men|women|person|people|fellow|preacher|servant|cook)\b")
CLASSIFIED_MAX_FRAC = 0.15   # a run of items, never the whole department:
                             # three FOR SALE items on the Brunswick page
                             # are 0.09
CLASSIFIED_MAX_ITEMS = 6
CLASSIFIED_DISPLAY = 1.4     # a row this many body heights tall, under one that
                             # is not, starts a new item (a heading of some kind)
PAPER_ROW = 0.02             # _to_paper(): a small-image row at most this dark
                             # over the column is paper (leading between lines)
CLASSIFIED_PARA_GAP = 1.0    # a row gap over this many body heights starts a
                             # new item. ⚠️ Measured between two pages that
                             # pull opposite ways: the Augusta Chronicle of
                             # 8 March 1874 sets its notices 1.29 body heights
                             # apart with no rule between them (at PARA_GAP,
                             # 1.3, the whole column was one item), and the
                             # 1873 paper on sn85034215 leads its LINES 0.79
                             # apart (at 0.7 every line was an item). The
                             # Brunswick News of 1927: items 1.4-1.6, lines 0-0.3
CLASSIFIED_HEAD_WORDS = 4    # a one-row segment of this many words or fewer,
                             # from the list, is a heading: an item's own
                             # ("Wanted to Rent", 1873) or the category's
                             # subhead over LEAD— items ("FOR RENT", 1927)
CLASSIFIED_UNREAD_GAP = 3.0  # a gap between items of this many body heights
                             # holds something the OCR did not read -- the
                             # next category's subhead in display type -- and
                             # ends the run there
LOCAL_SPAN = 0.06            # local_column(): rows either side of the seed,
                             # of the page's height, over which a gutter is
                             # judged (about a dozen body lines)
LOCAL_REACH = 0.25           # ...and this much of the page's width either side
LOCAL_GUTTER = 0.001         # ...a run of this many clear image columns (5px
                             # on a 5,152px page, never under 4) is a gutter:
                             # word spaces in justified type do not line up
                             # over a dozen rows. The 20px Brunswick gutter
                             # holds 8 clear each side of its dotted rule; the
                             # Georgian's holds 4-5 each side of a solid one
LOCAL_SLICES = 4             # ...the band judged in this many horizontal
                             # slices, a boundary counted when at least
LOCAL_AGREE = 2              # ...this many of them carry it (a river wobbles
                             # out of line; a running head or banner empties
                             # a slice or two), within
LOCAL_DRIFT = 0.004          # ...this much of the page's width (17px on the
                             # Georgian, whose skew moves a rule 8px a slice)
LOCAL_CLEAR = 0.06           # ...clear meaning a column with at most this
                             # share of ink over the slice: dirty paper
                             # binarizes to none, the lightest body type on
                             # the Brunswick page to 0.05-0.20
LOCAL_WIDE = 0.006           # ...a clear run this wide (30px on the Brunswick
                             # page) is a gutter by itself. ⚠️ Not 0.003: the
                             # Brunswick News of 24 March 1930 sets its want
                             # ads so loose that a 17px river ran through
                             # them; every narrow gutter measured (Brunswick
                             # 1927, the Georgian, Augusta 1874) carries a
                             # rule, and the rule structure below finds it
LOCAL_RULE = 0.30            # ...and an inked body no wider than LOCAL_WIDE
                             # peaking at this much ink, with LOCAL_GUTTER of
                             # clear beyond it on each side, is a column rule
                             # in its gutter -- dotted (Brunswick) or solid
                             # (the Georgian, 1.0). ⚠️ At 0.15 the faint
                             # Brunswick text qualified column after column:
                             # a stroke is a row of ink, and paper 5px away
                             # is ordinary inside light type
MAX_BLOCK_FRAC = 0.25
MAX_BLOCK_W = 0.45       # a block wider than this of the page is not one item
MARKET_MAX_FRAC = 0.40   # a market crop runs from its own section heading to
                         # the next one, an ad or unrelated matter, or this
                         # much of the page, whichever comes first. Raised
                         # from 0.15 on 13 September 2026, his complaint on
                         # the Augusta Herald of 19 February 1918 ("this
                         # crop was fine, but it could have been wider") --
                         # the real ceiling now, since the row walk below
                         # stops at the next section heading well before
                         # this in the ordinary case.
MIN_BLOCK_ROWS = 4
PARA_GAP = 1.3           # a row gap this many body heights is a paragraph break
MARKET_ROWS = 80         # ...and failing one (a market section with no
                         # visible paragraph gap at all -- the Marietta
                         # Journal sets its own with no extra lead), this
                         # many rows past the hit before the walk gives up
                         # looking for one. Raised from 10 the same day:
                         # that figure capped the walk at a couple of short
                         # paragraphs and was what kept a market crop from
                         # ever reaching the next section's own heading.
                         # MARKET_MAX_FRAC is the real ceiling now.
HEADLINE_MAX_FRAC = 0.16 # a headline item deeper than this has taken a second
                         # headline or a story with it
MIN_BLOCK_FRAC = 0.015
RULE_ISOLATION = 2       # small-image rows either side of a candidate rule
                         # row that must themselves read close to paper
RULE_PAPER_MAX = 0.15    # ...that close.
RULE_CANDIDATE_MIN_DARK = 0.30
                         # a row this dark is worth testing for isolation.
                         # ⚠️ LOWER than rules.HRULE_MIN_DARK (0.45) on
                         # purpose, and only safe because isolation does
                         # the real discriminating now: on the Augusta
                         # Herald of 19 February 1918, 13 September 2026,
                         # the real rule above a "PRODUCE MARKET" heading
                         # measured 0.430 -- BELOW the old bare
                         # HRULE_MIN_DARK test, so it was missed entirely
                         # -- while two rows up, tight body-text leading
                         # with no rule at all measured 0.475, ABOVE it,
                         # and was wrongly read as one. A bare threshold on
                         # any row in the gap cannot tell a thin printed
                         # rule from a dense line of type, because on a
                         # page this compressed a single text row is only
                         # a few small-image pixels tall and both can
                         # cross it. Shape is what tells them apart,
                         # measured on the same page: the real rule's own
                         # near neighbours read 0.00-0.01 (isolated), every
                         # false one's read 0.31-0.48 (part of a multi-row
                         # glyph cluster) -- which is also why the floor
                         # can safely drop: RULE_PAPER_MAX rejects a
                         # non-isolated candidate regardless of how dark
                         # its own row reads.
RULE_MAX_RUN = 2         # a run of CONSECUTIVE candidate-dark rows longer
                         # than this is not a printed rule, whatever sits
                         # outside the run. ⚠️ Found the same day: the
                         # rule under the left half of a split two-column
                         # "COTTON MARKET" banner (13 September 2026, see
                         # wide_heading_split() below) prints TWO rows
                         # wide, and checking each of its rows against its
                         # immediate ±RULE_ISOLATION neighbour made them
                         # shadow each other -- row 1 of the pair sees row
                         # 2 as a dark neighbour and fails isolation, and
                         # row 2 sees row 1 the same way, so a real rule
                         # was missed by the very isolation check meant to
                         # find it. Checking the whole RUN's outside edges
                         # instead fixes that -- but checked naively (no
                         # run-length cap) it also wrongly reads the false
                         # rule's own glyph cluster as one big rule, since
                         # what sits OUTSIDE that whole 4-row cluster is
                         # paper too. The two real rules measured here run
                         # 1 and 2 rows; the false ones run 3 and 4 -- so
                         # a cap of 2 keeps both without reopening that.


def wordlike(tok):
    t = tok.strip(".,;:!?()[]\"'“”‘’-")
    return len(t) >= 2 and sum(ch.isalpha() for ch in t) >= 0.8 * len(t)


def legibility(words):
    toks = [w[4] for w in words if w[4].strip()]
    if len(toks) < MIN_TOKENS:
        return 0.0, len(toks)
    return sum(1 for t in toks if wordlike(t)) / float(len(toks)), len(toks)


READING_ROW_TOL = 0.5    # reading_order(): a word joins a row when its top is
                         # within this of the larger of its height and the
                         # row's reference word's...
READING_DROP_INITIAL = 2.5  # ...except that a word more than this many median
                         # heights tall is a drop initial when ordinary words
                         # follow it BESIDE it (to its right, within its
                         # height), and is not their reference: the first
                         # ordinary word in the row is, and until there is
                         # one, the ordinary word's own height sets the
                         # tolerance. The Savannah Morning News of 9 February
                         # 1890, page 8, set "BECAUSE" with a three-line B
                         # (406 px against a 151-px median); its height
                         # widened the tolerance to 203 px, took in the two
                         # lines beside it and read them interleaved,
                         # "BECAUSE contract our is installment the fairest
                         # sale", in an alt posted 18 October 2026. A row of
                         # display type is matched exactly as before.


def reading_order(words):
    """Words in reading order: rows by top, then left to right."""
    words = sorted(words, key=lambda w: (w[1], w[0]))
    if not words:
        return []
    heights = sorted(w[3] for w in words)
    tall = READING_DROP_INITIAL * heights[len(heights) // 2]
    rows = []
    for w in words:
        if rows:
            row = rows[-1]
            ref = row[0]
            if ref[3] > tall and w[3] <= tall and w[0] >= ref[0] + 0.25 * ref[2] \
                    and w[1] < ref[1] + ref[3]:
                ordinary = [x for x in row if x[3] <= tall]
                ref = ordinary[0] if ordinary else None
                h = max(ref[3], w[3]) if ref else w[3]
                ref = ref or row[0]
            else:
                h = max(ref[3], w[3])
            if abs(w[1] - ref[1]) <= READING_ROW_TOL * h:
                row.append(w)
                continue
        rows.append([w])
    out = []
    for r in rows:
        out.extend(sorted(r, key=lambda w: w[0]))
    return out


def ocr_text(words):
    t = " ".join(w[4] for w in reading_order(words))
    return " ".join(t.split())


TOKEN_RE = re.compile(r"[a-z]+")
BAND_ALT_CHARS = 300
MARKET_ALT_CHARS = 1600  # everygeorgia_post.py's ALT_MAX is 1900 and the
                         # market alt's own wrapper ("Market report from
                         # ..., reading: ...") runs to about 150-250 chars
                         # of that depending on the title, so this leaves
                         # headroom. Added 13 September 2026 when the
                         # section-walk widened the crop (and so the OCR
                         # text it carries) well past what alt_text()'s own
                         # blunt end-of-string truncation could cut
                         # cleanly; that truncation stays as a backstop,
                         # this is what actually does the cutting now.


def cut_band(words, limit=BAND_ALT_CHARS):
    """The band's words for the alt: whole if they fit, else cut at the last
    item boundary (transcribe.join_items puts a period between items) or,
    failing one in the first half, at a word, and closed with an ellipsis.
    The period before the ellipsis is dropped so it reads "…WITH WILSON…"
    and not "WILSON.…"."""
    if len(words) <= limit:
        return words
    head = words[:limit]
    at = head.rfind(". ")
    if at < limit // 2:
        at = head.rfind(" ")
    if at <= 0:
        at = limit
    return head[:at].rstrip().rstrip(".") + "…"


def tokens(text):
    """⚠️ Not crop_frequency.norm(), which returns ONE token (the longest
    alphabetic run of a single OCR word). Fed a whole transcription it
    returned one word, and the first version of both passes below scored
    that one word: every advertisement had no advertising words and a
    transcription carrying "negro" reached REVIEW instead of REFUSE."""
    return TOKEN_RE.findall((text or "").lower())


def ad_markers(text):
    hits = {t for t in set(tokens(text)) if t in AD_WORDS}
    if PRICE_RE.search(text or ""):
        hits.add("$")
    return hits


def vocabulary_hits(text):
    fake = [(0, 0, 0, 0, t) for t in tokens(text)]
    return set(score(fake, SUBJECT_PREFIXES)) | set(score(fake, NEGRO_PREFIXES))


TABULAR = 0.12           # share of tokens carrying a figure in a market
                         # column. ⚠️ Not a clean table: the Savannah
                         # Morning News's commercial column of 6 February
                         # 1873 runs "Bacon.—clear rib sides 10 cts,
                         # shoulders 7 cts" as prose, and its figures OCR
                         # with a letter or two attached ("16@17c").


def tabular(words):
    toks = [w[4].strip() for w in words if w[4].strip()]
    if not toks:
        return 0.0
    figs = [t for t in toks if any(ch.isdigit() for ch in t) and sum(ch.isalpha() for ch in t) <= 2]
    return len(figs) / float(len(toks))


def _curl(s):
    """Quotes curled by position, by pictures.curl(). Until 5 October 2026
    this closed every double quote, so a quotation inside a transcription
    opened with a closing mark: the Cordele Dispatch article of 31 March
    1920 read ”labor”. The cartoon lane had already met it and written the
    positional curler; this is the same function, not a second copy."""
    from pictures import curl
    return curl(s)


def _loosen(box, coords, wfrac, hfrac):
    """A box with a margin of the page's own proportions on each side,
    clamped to the page. His request, 11 September 2026, on the Dublin
    article: "zoom out a little bit... it doesn't have to be quite so
    tight, and can include surrounding text, as long as the hed/article
    is the focus." The margin is a fraction of the PAGE, not of the box,
    so a one-line headline and a six-line one get the same air."""
    cw, ch = coords["width"], coords["height"]
    mx, my = int(cw * wfrac), int(ch * hfrac)
    x0 = max(0, box[0] - mx); y0 = max(0, box[1] - my)
    x1 = min(cw, box[0] + box[2] + mx); y1 = min(ch, box[1] + box[3] + my)
    return (x0, y0, x1 - x0, y1 - y0)


LOOSE_W = 0.035          # margin either side of a headline or article, of
LOOSE_H = 0.018          # the page's width, and above and below, of its height


def _fetch(page, box_ocr, width=CROP_WIDTH):
    image_box = page.to_image(box_ocr)
    w = min(width, image_box[2])
    data = page.fetch_crop(image_box, w)
    npc._open_image(data)
    return image_box, data


def _verdict(lane, lccn, date, crop_words, page_words, have):
    crop_hits, page_hits = set(), set()
    for prefixes in (SUBJECT_PREFIXES, NEGRO_PREFIXES):
        crop_hits |= set(score(crop_words, prefixes))
        page_hits |= set(score(page_words, prefixes))
    v = gates.check(lane, lccn, date, crop_hits=crop_hits, page_hits=page_hits,
                    have_geometry=have)
    if v.outcome == gates.REFUSE:
        raise npc.Refused("; ".join(v.reasons))
    return v, sorted(page_hits)


def _review(verdict, reason):
    """The verdict downgraded to REVIEW with `reason` added: a hit in the
    words a MODEL read out of the crop (the band under a nameplate, a
    transcribed headline, article or advertisement), which gates.check()
    never saw because the OCR could not read them. REVIEW is queued for a
    person and never posted, exactly as the page gate's is. Until
    11 September 2026 these raised Refused; his call: "I'd like to look at
    them."
    """
    return gates.Verdict(gates.REVIEW, list(verdict.reasons)
                         + [f"{reason}; a person decides, this is not a rejection"])


def _result(lane, page, meta, date, ed, box, image_box, data, verdict,
            page_hits, words, generated, extra=None):
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(data))
    r = {
        "lccn": page.lccn, "date": date, "edition": ed, "seq": page.seq, "lane": lane,
        "verdict": verdict, "postable": verdict.postable,
        "band_fraction": box[3] / float(page.coords()["height"]),
        "extended": False, "meta": meta, "url": page.url,
        "image_box": image_box, "size": (im.width, im.height),
        "words_in_band": [], "page_hits": page_hits,
        "words": words, "generated": generated,
        "caption": "", "alt": "", "credit": f"{page.url}  (Georgia Historic Newspapers, Digital Library of Georgia)",
        "bytes": data,
    }
    r.update(extra or {})
    return r


def _meta(lccn, date, lane=None):
    meta = npc.roster().get(lccn)
    if meta is None or meta.get("postable") != "yes":
        raise npc.Refused(f"{lccn} has no NoC-US issue recorded")
    if gates.CUTOFF and date >= gates.CUTOFF:
        raise npc.Refused(f"{date} is on or after the cutoff")
    floor = gates.earliest(lane) if lane else None
    if floor and date < floor:
        raise npc.Refused(f"era gate: {lane} starts at {floor}")
    return meta


NAMEPLATE_CONTEXT = 0.50  # of the page's height below the masthead band: the
                          # fold. Was 0.14 ("the lead headlines, not the fold",
                          # his request of 11 September 2026), then 0.32 that
                          # evening ("Can we make the clip deeper?"), then 0.50
                          # an hour later ("Want to go as deep as possible",
                          # settled on the fold as the deepest setting that
                          # costs no resolution). Measured on the Dawson
                          # Journal (1867) and the Cordele Dispatch (1925):
                          # 58 percent of the page, 1600 wide, under 700 KB.
                          # At 0.70 the 1867 page already exceeds Bluesky's
                          # ~1 MB and fit_image shrinks it to 1280 wide; at 1.00
                          # both pages are whole and the Cordele one is 2048
                          # tall, past the client's 2000 px cap. The band the
                          # model transcribes for the vocabulary check grows
                          # with it (about a minute at 0.32).


def clip_nameplate(lccn, date, ed=1, log=print):
    """The nameplate lane's crop, extended down into the top of the page.

    ⚠️ This reopens the one risk the nameplate lane never had. Its safety
    case was that a paper's name cannot be about a lynching; the band under
    it can, and the OCR cannot be trusted to say so (the Banner-Herald's
    unread headline). So the extension is transcribed by the model and
    scored against the vocabulary prefixes exactly as a headline is, and a
    hit sends the post to REVIEW (a refusal until 11 September 2026; his
    call: "I'd like to look at them"). The alt keeps the nameplate description
    and adds the transcription, labelled."""
    r = npc.clip(lccn, date, ed)
    page = ghn_api.front_page(lccn, date, ed)
    c = page.coords()
    cw, ch = c["width"], c["height"]
    band_h = int(r["band_fraction"] * ch)
    ext = (0, 0, cw, min(ch, band_h + int(NAMEPLATE_CONTEXT * ch)))
    below = (0, band_h, cw, ext[3] - band_h)
    _, strip = _fetch(page, below, width=1600)
    # ⚠️ Display type only (transcribe.BAND_PROMPT): the body text in the
    # strip is the OCR's to read and the page gate's to screen. An empty
    # string is a band with no display type, which is a pass; None is a
    # call that failed.
    # ⚠️ max_chars 8000, not 2000: at the fold (NAMEPLATE_CONTEXT 0.50) the
    # Dawson Journal's band came back at 2,701 and 2,118 characters and was
    # refused for LENGTH on 11 September 2026, so the poster skipped the one
    # page it was meant to repost. The band's words serve the vocabulary
    # check and are cut to 300 for the alt; length is no reason to refuse.
    words = transcribe.transcribe(strip, date[:4], log=log, max_chars=8000,
                                  prompt=transcribe.BAND_PROMPT)
    if words is None:
        raise npc.Refused("the band under the nameplate could not be transcribed")
    hits = vocabulary_hits(words)
    if hits:
        r["verdict"] = _review(r["verdict"], f"the band under the nameplate carries {sorted(hits)}")
        r["postable"] = False
    image_box, data = _fetch(page, ext, width=1600)
    r.update({"seq": 1, "words": _curl(cut_band(words)) if words else "",
              "generated": bool(words),
              "bytes": data, "image_box": image_box,
              "band_fraction": ext[3] / float(ch), "context": True})
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(data)); r["size"] = (im.width, im.height)
    return r


INNER_SHARE = 0.0        # share of headline and article draws that go to an
                         # inner page. His ask, 11 September 2026: "pull heds/
                         # articles from inside pages, too." ⚠️ MEASURED THE
                         # SAME DAY AND SET TO ZERO: 25 tries on pages 2, 3
                         # and 5 of six dailies, 1895-1926, gave five passes,
                         # of which one was news (Dr. Crippen's hanging, the
                         # Augusta Herald, 1910), one a poem, two soap and
                         # stove-wood advertisements the marker test could
                         # not see, and one a masthead. Inner pages in this
                         # corpus are advertising. The capability stays for a
                         # hand-picked page (`--seq` through clip()); raise
                         # this only with a better test for an ad than words.
INNER_MAX_SEQ = 8        # no deeper than this: past it a daily is classifieds
RUNNING_HEAD = 0.05      # the top of an inner page is the running head, skipped


def choose_page(lccn, date, ed, seq=None):
    """The page a headline or article is taken from. seq given: that page.
    Otherwise a seeded draw: the front page INNER_SHARE of the time less,
    else a random inner page up to INNER_MAX_SEQ. Seeded by the issue, so
    a dry run and the live run that follows it agree."""
    import random
    pages = ghn_api.issue_pages(lccn, date, ed)
    if seq:
        if seq < 1 or seq > len(pages):
            raise npc.Refused(f"no seq-{seq} in this issue")
        return pages[seq - 1]
    rng = random.Random(f"{lccn}:{date}:page")
    if len(pages) < 2 or rng.random() >= INNER_SHARE:
        return pages[0]
    return pages[rng.randint(2, min(len(pages), INNER_MAX_SEQ)) - 1]


ABOVE_GAP = 0.8          # of the item's first line height: the most paper between
ABOVE_MIN, ABOVE_MAX = 0.5, 2.5   # it and a top line the OCR never read, and
ABOVE_RULE = 0.85        # that line's own height; a row this dark is a rule, a stop
ABOVE_PAPER = 0.06       # a row this clear is paper (grey film reads 0.03: Atlanta Georgian and News, 28 November 1910)


def _display_above(pi, box, inside, floor, words_all=None):
    """`box` grown UP to a line of display type directly above it that the
    OCR never read, measured from the pixels.

    ⚠️ 25 September 2026. Big display type is what OCR reads worst, and a
    headline whose top line it missed started below it: "WILLIE WHITLA" above
    "IS RESTORED TO HIS FATHER", "WARSHIPS ORDERED" above "READY TO STEAM"
    (Atlanta Georgian, 23 March and 6 December 1909), "GOVERNMENT SELLS" above
    "$277,718 WORTH" (1927). Measured above each: paper for 0 to 15 rows, then
    a band of lettering about one line of the item tall (0.3 to 0.6 dark a
    row). A printed rule (0.98 above "THIRD GEORGIA GOING TO CUBA") or the
    nameplate stops it, and a band under half a line is body text, never a
    headline line. One line only."""
    per = pi.page.scale * pi.scale
    t0 = min((w[1] for w in inside), default=box[1])   # the first line the OCR read
    top_row = [w for w in inside if w[1] <= t0 + 0.5 * max(1, min(w[3] for w in inside))] \
        if inside else []
    lh = max((w[3] for w in top_row), default=0) * per
    if lh < 4:
        return box
    x0 = int((box[0] + 0.05 * box[2]) * per); x1 = int((box[0] + 0.95 * box[2]) * per)
    y = pi.y_small(box[1]) - 1
    stop = pi.y_small(floor) if floor else 0
    dark = lambda yy: pi.row_dark(x0, x1, yy, yy + 1)[0]
    gap = 0
    while y > stop and dark(y) < ABOVE_PAPER:
        gap += 1; y -= 1
        if gap > ABOVE_GAP * lh:
            return box
    band_bottom, paper = y, 0
    while y > stop:
        d = dark(y)
        if d >= ABOVE_RULE:
            return box
        paper = paper + 1 if d < ABOVE_PAPER else 0
        if paper >= 2:
            break
        y -= 1
    else:
        return box                              # ran into the nameplate or the page top
    band = band_bottom - (y + paper)
    if not ABOVE_MIN * lh <= band <= ABOVE_MAX * lh:
        return box
    new_top = int((y + paper) / float(pi.page.scale * pi.scale))
    # ⚠️ The line taken must be one the OCR MISSED. A strip holding small
    # type or a dateline is the paper's furniture: without this the walk took
    # "GRIFFIN DAILY NEWS" and its dateline (11 February 1926) and the
    # Chronicle's "VOL. 91 ... ATHENS, GA., TUESDAY, MARCH 6, 1923" row.
    strip = nameplate.words_in(words_all, (box[0], new_top, box[2], box[1] - new_top)) \
        if words_all is not None else []
    if any(w[3] * per < 0.5 * lh for w in strip) or DATELINE.search(ocr_text(strip)):
        return box
    return (box[0], new_top, box[2], box[1] + box[3] - new_top)


def _headline_item(c, page, diagnostics=None, max_width=None):
    """(box, words inside) of the topmost display item below the nameplate
    that is not itself an advertisement, or None. On an inner page there is
    no nameplate, and the running head at the top is skipped instead.

    `diagnostics`: passed through to items.box_with_deck() for crop_closure_
    check.py's own use -- see closure_margins() below. items.snapped()
    already ran box_with_deck once, undiagnosed, to build the candidate
    list this walks; the winning candidate's own `seg` is run through it a
    SECOND time, with diagnostics on, rather than instrumenting the first
    pass for every candidate this never returns. Pure and cheap (no
    network, no image fetch), so the redundant call costs nothing on the
    hot posting path, where no caller ever passes diagnostics."""
    floor = RUNNING_HEAD * c["height"] if page.seq > 1 else 0
    # ⚠️ "Below the nameplate" is now literal. On the Atlanta Georgian and
    # News of 3 July 1907 the topmost display item was the nameplate's own
    # lower half and dateline, and it POSTED at 18:41 KST on 11 September
    # 2026 as a headline reading "AND NEWS LANTA, GA., WEDNESDAY, JULY"
    # (deleted). A front page's floor is the bottom of the nameplate band the
    # nameplate lane itself finds, when it finds one.
    if page.seq == 1:
        np_box = nameplate.nameplate_box(c["words"], c["width"], c["height"])
        if np_box:
            floor = max(floor, np_box[1] + np_box[3])
    pi = rules.PageInk(page)
    for s, raw, seg in items.snapped("headline", page, c, pi):
        if s[1] < floor:
            continue
        # ⚠️ The article lane asks for one column's item: the topmost item on
        # a front page is often a banner across the page, and until
        # 25 September 2026 that ended the lane's look at the page ("article
        # item too wide", 15 of 60 pages) when a column headline sat below.
        if max_width is not None and s[2] > max_width * c["width"]:
            continue
        inside = nameplate.words_in(c["words"], s)
        if len(ad_markers(ocr_text(inside))) >= AD_MARKERS:
            continue
        if diagnostics is not None:
            items.box_with_deck(seg, c["words"], c["width"], c["height"], pi,
                                diagnostics=diagnostics)
        # Up to two lines: "DRAGGED TO DEATH / UNDER CAR WHEELS" above "IS
        # 5-YEAR-OLD BOY" (Atlanta Georgian, 17 December 1910) lost both.
        grown = _display_above(pi, s, inside, floor, c["words"])
        if grown != s:
            grown = _display_above(pi, grown, inside, floor, c["words"])
        return grown, (nameplate.words_in(c["words"], grown) if grown != s else inside)
    return None


# _picture_box(): a headline that titles a picture inside a printed box is
# cropped to the box. His call, 5 October 2026, on the Atlanta Georgian and
# News of 23 November 1910 ("New Jewish Alliance Building"), with the whole
# box drawn as the reference: the headline lane shipped the title line alone,
# 1.6 percent of the page, with the top of the architect's drawing cut off
# under it. Every figure below was measured on that page, in small-image
# pixels (1400 wide).
# ⚠️ border_box() cannot see that box, and loosening it to do so would move
# the ad lane's tuned pages: the box has no top border of its own (it hangs
# from the page's dateline rule) and its right side is a column rule that
# runs on down the page, so its sides bridge into the nameplate (run_t 60
# against a top rule at 179) and the pair reads as a page cell. vrules()
# cannot even offer the sides: every column of the halftone is a "rule" at
# BOX_MIN_VRULE, and the merge ran 598 to 1174 as one band, picture, type,
# right border and gutter together, its mean at 884.
# So the sides are read on the HEADLINE'S OWN ROWS, where there is no
# picture to blur them: there the border columns are solid (1.0 inked at
# 583-590 and 1154/1161) and nothing else comes close.
PICBOX_SIDE_INK = 0.9    # a border column on the headline's rows is at least
                         # this inked
PICBOX_SIDE_REACH = 0.12 # ...and within this of the page's width of the
                         # headline (68 and 80 px measured: the title is
                         # centred in the box)
PICBOX_SIDE_GAP = 4      # ...a double line's two strokes are this close (px)
PICBOX_RUN_GAP = 2       # a side's own stroke is unbroken: rows bridged (px)
PICBOX_TOP_REACH = 4     # the top rule is within this many text heights above
                         # the headline
PICBOX_DARK = 0.80       # a picture row: this share of the box's width inked
PICBOX_PICTURE = 10      # ...for at least this many text heights of rows
PICBOX_WORDS = 0.15      # ...and the OCR read words on at most this share of
                         # those rows: a halftone is a hole in the OCR
PICBOX_MAX_FRAC = 0.50   # a box deeper than this of the page is not one item


def _picture_box(pi, coords, box):
    """The printed box round a headline that titles a picture, as an OCR-
    space box, or None, in which case the caller crops as it always has.
    See the comment above PICBOX_SIDE_INK for why border_box() is not used.

    1. SIDES: walking out from the headline on its own rows, the first column
       at least PICBOX_SIDE_INK inked on each side, within PICBOX_SIDE_REACH,
       taken with any second stroke PICBOX_SIDE_GAP beyond it (a double line).
    2. TOP: the first full-width rule (rule_finder) above the headline within
       PICBOX_TOP_REACH text heights; else the headline's own top.
    3. BOTTOM: walking down, the first full-width rule at which a side's own
       stroke ENDS. The rule under the picture's caption (row 570) is crossed
       by both sides and walked past; at the box's bottom rule (779-782) the
       left side stops at 782. A column rule that runs on is not an end, so
       an ordinary headline between column rules never closes here.
    4. A PICTURE between the headline and the bottom: PICBOX_PICTURE text
       heights of rows at least PICBOX_DARK inked across the box, with the
       OCR reading words on few of them. Without one this is a headline in a
       column and the lane keeps its own crop.
    5. No deeper than PICBOX_MAX_FRAC of the page."""
    med = nameplate.page_median_height(coords["words"]) or 1
    per = pi.page.scale * pi.scale
    text_h = med * per
    sx, sy, sw, sh = (int(v) for v in pi.from_ocr(box))
    sy0, sy1 = max(0, sy), min(pi.h, sy + sh)
    if sy1 <= sy0:
        return None
    cd = pi.col_dark_in(sy0, sy1)
    reach = int(pi.w * PICBOX_SIDE_REACH)

    def side(start, stop, step):
        x = start
        while x != stop and 0 <= x < pi.w:
            if cd[x] >= PICBOX_SIDE_INK:
                inner = outer = x
                k = x + step
                while 0 <= k < pi.w and abs(k - outer) <= PICBOX_SIDE_GAP:
                    if cd[k] >= PICBOX_SIDE_INK:
                        outer = k
                    k += step
                return inner, outer
            x += step
        return None

    left = side(sx - 1, max(-1, sx - 1 - reach), -1)
    right = side(sx + sw, min(pi.w, sx + sw + reach), 1)
    if not left or not right:
        return None
    li, lo = left                                # inner, outer
    ri, ro = right
    if ro - lo < pi.w * rules.MIN_CELL_W or li - lo > pi.w * rules.BORDER_MAX_W \
            or ro - ri > pi.w * rules.BORDER_MAX_W:
        return None
    xa, xb = li + 3, ri - 2
    words = [(w[0] * per, w[1] * per, w[2] * per, w[3] * per, w[4]) for w in coords["words"]]
    is_rule = pi.rule_finder(text_h, words)

    def stroke_end(a, b):
        """Last row of the side strip [a, b] inked without a break longer
        than PICBOX_RUN_GAP, walking down from the headline."""
        y, gap, last = sy0, 0, None
        while y < pi.h:
            if any(pi.is_ink(x, y) for x in range(a, b + 1)):
                gap, last = 0, y
            else:
                gap += 1
                if gap > PICBOX_RUN_GAP:
                    break
            y += 1
        return last

    ends = [stroke_end(lo, li), stroke_end(ri, ro)]
    if None in ends:
        return None
    top = sy0
    for y in range(sy0 - 1, max(-1, sy0 - 1 - int(PICBOX_TOP_REACH * text_h)), -1):
        if is_rule(y, xa, xb):
            while y > 0 and is_rule(y - 1, xa, xb):
                y -= 1
            top = y
            break
    snap = max(3, int(text_h))
    bottom = None
    y = sy1
    while y < min(pi.h, sy0 + int(pi.h * PICBOX_MAX_FRAC)):
        if not is_rule(y, xa, xb):
            y += 1
            continue
        j = y
        while j + 1 < pi.h and is_rule(j + 1, xa, xb):
            j += 1
        if any(abs(e - j) <= snap for e in ends):
            bottom = j
            break
        y = j + 1
    if bottom is None or bottom - top > pi.h * PICBOX_MAX_FRAC:
        return None
    word_rows = set()
    for wx, wy, ww, wh, t in words:
        if sum(ch.isalpha() for ch in t) >= 3 and xa <= wx + ww / 2.0 < xb:
            word_rows.update(range(int(wy), int(wy + wh) + 1))
    dark = [yy for yy in range(sy1, bottom) if pi.row_share(yy, xa, xb) >= PICBOX_DARK]
    if len(dark) < PICBOX_PICTURE * text_h or \
            sum(1 for yy in dark if yy in word_rows) > PICBOX_WORDS * len(dark):
        return None
    return pi.to_ocr((lo, top, ro + 1 - lo, bottom + 1 - top))


# _headline_spread(): the headline lane's crop is two columns, his call of
# 5 October 2026 ("Build option 1"), on the Macon News of 21 June 1898 with his
# own crop as the reference: "DIRECT CABLE NOW" had shipped as its headline
# and decks alone, the margin slicing the next column's "FIFTY / WER" and the
# next headline's "TROOPS ARRIVED" mid-letter, with no line of story. He
# wanted the headline's column and the one beside it, from under the
# nameplate down to where the stories have begun. Every lane but this one
# already posted whole items (articles 13-22 percent of the page, cartoons
# 24-52); headlines ran 1.6 to 8.8.
HEADLINE_SPREAD = True   # on since 5 October 2026, his call on the eight
                         # renders ("I prefer all the new crops")
SPREAD_BODY_H = 1.3      # a body line's words are at most this many page
                         # medians tall; a deck or a headline is taller
SPREAD_BODY_RUN = 3      # body type has begun where this many body lines run
                         # in a row
SPREAD_BODY_LINES = 3    # ...and the crop takes this many lines of it (6
                         # ran the Macon neighbour into its next story's head)
SPREAD_MAX_FRAC = 0.60   # a spread deeper than this of the page is not one
SPREAD_WIDTH = 1600      # pixels: the nameplate's width, since a banner's
                         # spread carries several columns of type
SPREAD_MAX_CHARS = 1500  # the transcribed headlines of a spread, at most
SPREAD_MIN_COL = 0.06    # a column is at least this of the page wide
SPREAD_INK = 0.04        # a row of a strip carrying more ink than this is type
SPREAD_PICTURE = 15      # ...and a run of such rows taller than this many text
                         # heights is a picture, which a crop may cut (6 read
                         # "BONDS BEING SOLD HERE", ten tall, as a picture)
SPREAD_DISPLAY = 1.6     # a line this many text heights tall is display type
SPREAD_STACK_GAP = 1.5   # ...and one starting within this under another is the
                         # same headline's next line
SPREAD_EVEN = 0.8        # a neighbour narrower than this of the headline's own
                         # column was split by a stray gutter and is widened
SPREAD_BANNER = 0.40     # a headline whose column is this much of the page is
                         # a banner: the banner is the width, no neighbour


def _spread_lines(words, med):
    """OCR words grouped into lines by their vertical centres, top down, as
    (top, bottom, tallest word height)."""
    out = []
    for w in sorted(words, key=lambda w: w[1] + w[3] / 2.0):
        cy = w[1] + w[3] / 2.0
        if out and abs(cy - out[-1][3]) <= 0.5 * med:
            t, b, h, _ = out[-1]
            out[-1] = (min(t, w[1]), max(b, w[1] + w[3]), max(h, w[3]), cy)
        else:
            out.append((w[1], w[1] + w[3], w[3], cy))
    return [(t, b, h) for t, b, h, _ in out]


def _story_start(words, med, top):
    """(bottom of the crop, body found) for one column's words below `top`:
    SPREAD_BODY_LINES lines into the first run of SPREAD_BODY_RUN body-size
    lines; None if the column holds no such run."""
    lines = _spread_lines([w for w in words if w[1] >= top], med)
    run = 0
    for i, (t, b, h) in enumerate(lines):
        if h <= SPREAD_BODY_H * med:
            run += 1
            if run == SPREAD_BODY_RUN:
                start = i - SPREAD_BODY_RUN + 1
                end = min(len(lines) - 1, start + SPREAD_BODY_LINES - 1)
                return lines[end][1]
        else:
            run = 0
    return None


def _no_cut(rect, words, min_h, max_y1=None):
    """`rect` (x0, y0, x1, y1) moved until no DISPLAY word (taller than
    `min_h`) straddles an edge: the top down past one it crosses, the bottom
    DOWN past one (up above it only where down would pass `max_y1`), the
    sides out to take one in (his rule of 22 September 2026: err looser,
    never through lettering). ⚠️ A bottom moved UP climbed a page of stacked
    banners and second-tier heads to a strip (the Atlanta Georgian of
    27 September 1918, the Cordele Dispatch of 7 December 1924); moved down
    it passes a headline into its story, which is what the crop is for.
    ⚠️ Display type only. Body lines in neighbouring columns sit at offset
    heights, so a bottom moved up above one meets the next column's and climbs
    to the decks (the first try left three banner crops as strips); the
    dateline crosses every gutter, so sides moved out for it took in a third
    column. Both of his reference crops end through a line of body type,
    which is the natural place for a crop of the top of a page to stop."""
    x0, y0, x1, y1 = rect
    words = [w for w in words if w[3] > min_h]
    for _ in range(20):
        moved = False
        for wx, wy, ww, wh, _t in words:
            if wx + ww <= x0 or wx >= x1 or wy + wh <= y0 or wy >= y1:
                continue
            if wy < y0 < wy + wh:
                y0, moved = wy + wh + 1, True
            if wy < y1 < wy + wh:
                if max_y1 is None or wy + wh + 1 <= max_y1:
                    y1, moved = wy + wh + 1, True
                else:
                    y1, moved = wy - 1, True
            if wx < x0 < wx + ww:
                x0, moved = wx, True
            if wx < x1 < wx + ww:
                x1, moved = wx + ww, True
        # ...and a headline is not ended between its lines: display type
        # starting within one display height under the bottom carries it on
        # ("DAYTON STILL IN" / "CRITICAL SHAPE", Cordele Dispatch, 7 December
        # 1924, stopped after the first line)
        for wx, wy, ww, wh, _t in words:
            if wx + ww > x0 and wx < x1 and y1 <= wy <= y1 + min_h \
                    and (max_y1 is None or wy + wh + 1 <= max_y1):
                y1, moved = wy + wh + 1, True
        if not moved:
            break
    return x0, y0, x1, y1


def _ink_runs(pi, a, b, y_from, y_to):
    """Lines of type in the strip [a, b) between two rows, read from the
    pixels: (top, bottom) runs of rows carrying ink, a paper row ending one."""
    runs, start = [], None
    for y in range(max(0, y_from), min(pi.h, y_to)):
        if pi.row_share(y, a, b) > SPREAD_INK:
            if start is None:
                start = y
        elif start is not None:
            runs.append((start, y - 1))
            start = None
    if start is not None:
        runs.append((start, min(pi.h, y_to) - 1))
    return runs


def _settle_bottom(pi, x0, x1, y1, text_h, cap, strip):
    """The bottom moved down until, in every column-wide strip, it neither
    runs through a line of type nor stops between the lines of a headline:
    a line taller than SPREAD_DISPLAY text heights just above the bottom,
    with another such line starting within SPREAD_STACK_GAP text heights
    below it, carries the bottom past that one too. Never past `cap`."""
    tall, gap = SPREAD_DISPLAY * text_h, SPREAD_STACK_GAP * text_h
    look = int((SPREAD_PICTURE + 1) * text_h)    # wide enough to measure any line whole
    for _ in range(30):
        moved = False
        a = x0
        while a < x1:
            b = min(x1, a + strip)
            # a run taller than SPREAD_PICTURE text heights is a picture,
            # not a line: a crop may cut a picture, and backing off above the
            # Atlanta Georgian's stretcher-drill photograph (27 September
            # 1918) climbed the bottom to the banners
            runs = [r for r in _ink_runs(pi, a, b, y1 - look, y1 + look)
                    if r[1] - r[0] + 1 <= SPREAD_PICTURE * text_h]
            for t, e in runs:
                if t < y1 <= e:                           # cut through a line:
                    if e + 1 <= cap:                      # take it, or, past
                        y1, moved = e + 1, True           # the cap, leave it
                    elif t - 1 < y1:                      # out ("BONDS BEING
                        # SOLD HERE"), with half a text height of clearance:
                        # a faint top edge reads as paper and left a sliver.
                        # ⚠️ The cap follows it up: otherwise the next line
                        # pushes the bottom back down and the two oscillate,
                        # which left the Atlanta Georgian of 27 September
                        # 1918 cut through the very line it had backed off
                        y1, moved = t - max(2, int(text_h / 2)), True
                        cap = y1
            above = [r for r in runs if r[1] < y1]
            below = [r for r in runs if r[0] >= y1]
            if above and below:
                (ta, ea), (tb, eb) = above[-1], below[0]
                if ea - ta + 1 >= tall and eb - tb + 1 >= tall and tb - y1 <= gap:
                    if eb + 1 <= cap:
                        y1, moved = eb + 1, True
                    else:
                        # a stack that cannot be finished under the cap is
                        # left out whole ("UPRISING IN / GERMANY IS
                        # PREDICTED", Atlanta Georgian, 27 September 1918)
                        y1, moved = ta - max(2, int(text_h / 2)), True
                        cap = y1
            a = b
        if not moved:
            break
    return y1


# _columns_picture(): the story's column with its neighbours kept WHOLE, from
# the dateline row down. His call, 17 December 2026 ("Build B"), on five held
# crops he found too tight (Atlanta Georgian 6 December 1909, Cordele Dispatch
# 14 December 1925, Augusta Herald 13 January 1916 and 11 June 1909): a column
# plus a margin sliced the next column's headlines in half. Chosen over a wider
# margin (which still slices) and over the top of the page at full width.
# Used by the article lane, and by the headline lane where no spread is found.
# ⚠️ A column edge is a gutter clear (or ruled) down every row the crop shows,
# so a headline or picture set across two columns joins them into one.
COLS_MIN_DEPTH = 0.28    # the crop runs at least this much of the page deep
COLS_MAX_WIDTH = 0.75    # neighbours are dropped beyond this much of the width


def _columns_picture(pi, coords, box, bottom, floor, page_seq):
    """OCR-space (x, y, w, h) of `box`'s column and up to two whole neighbours
    (one each side, or two on one side at the page's edge), from the dateline
    row to at least `bottom`; None when no neighbour column can be told apart,
    and the caller crops as before."""
    H = coords["height"]
    med = nameplate.page_median_height(coords["words"]) or 1
    per = pi.page.scale * pi.scale
    text_h = med * per
    words = [(w[0] * per, w[1] * per, w[2] * per, w[3] * per, w[4]) for w in coords["words"]]
    bx, by, bw = box[0] * per, box[1] * per, box[2] * per
    floor_s = int(floor * per) if (page_seq == 1 and floor) else 0
    top_s = max(floor_s, int(by - pi.h * LOOSE_H))
    fl, fr = pi.film_edges()
    cap = min(pi.h, int(top_s + SPREAD_MAX_FRAC * H * per))
    y1 = min(cap, max(int(bottom * per), int(top_s + COLS_MIN_DEPTH * H * per)))
    cols = pi.col_dark_in(int(by), max(int(by) + 1, y1))
    min_col = pi.w * SPREAD_MIN_COL
    # display lines below the story's top, words joined across word gaps: a
    # headline set over two columns ("MURDER MYSTERY BAFFLES", Augusta Daily
    # Herald, 11 June 1909) leaves the rule below it solid enough to pass for
    # a column edge all the way down, and the crop cut it mid-word
    spans = []
    for w in sorted((w for w in words if w[3] > SPREAD_DISPLAY * text_h and by <= w[1] < y1),
                    key=lambda w: (round((w[1] + w[3] / 2) / w[3]), w[0])):
        cy = w[1] + w[3] / 2
        if spans and abs(cy - spans[-1][2]) <= 0.4 * w[3] and 0 <= w[0] - spans[-1][1] <= w[3]:
            spans[-1] = (spans[-1][0], w[0] + w[2], cy)
        else:
            spans.append((w[0], w[0] + w[2], cy))
    edges = [fl]
    for g0, g1 in pi.gutters():
        x = (g0 + g1) // 2
        seg = cols[g0:g1] or [0.5]
        if x - edges[-1] >= min_col and fr - x >= min_col \
                and (min(seg) <= COLUMN_CLEAR or max(seg) >= COLUMN_RULE) \
                and not any(a + text_h < x < b - text_h for a, b, _ in spans):
            edges.append(x)
    edges.append(fr)
    n = len(edges) - 1
    i = next((k for k in range(n) if edges[k] <= bx + bw / 2 < edges[k + 1]), None)
    if i is None or n < 2:
        return None
    a = max(0, min(i - 1, n - 3))
    b = min(n, a + 3)
    while b - a > 2 and edges[b] - edges[a] > pi.w * COLS_MAX_WIDTH:
        if a < i and (b - 1 == i or edges[a + 1] - edges[a] >= edges[b] - edges[b - 1]):
            a += 1
        else:
            b -= 1
    x0, x1 = edges[a], edges[b]
    if x1 - x0 > pi.w * COLS_MAX_WIDTH:
        return None
    # the dateline row over the story, as the headline spread takes it
    if page_seq == 1:
        above = [w for w in words if x0 <= w[0] + w[2] / 2 < x1 and w[3] <= SPREAD_BODY_H * text_h * 1.5
                 and by - 8 * text_h <= w[1] + w[3] < by and w[1] >= floor_s]
        if above:
            top_s = max(floor_s, int(min(w[1] for w in above) - text_h))
    # ⚠️ _settle_bottom reads tightly leaded small type as one tall stack,
    # runs to the cap and then climbs the whole page back (Augusta Herald, 13
    # January 1916: 730 px to 233). A bottom it lifts far is not taken: a crop
    # of the top of a page may end through body type (_no_cut keeps display).
    settled = _settle_bottom(pi, x0, x1, y1, text_h, cap, int(min_col))
    if settled >= y1 - 8 * text_h:
        y1 = settled
    else:
        y1 = _no_cut((x0, top_s, x1, y1), words, SPREAD_BODY_H * text_h, max_y1=cap)[3]
    if y1 <= by:
        return None
    return pi.to_ocr((x0, top_s, x1 - x0, y1 - top_s))


def _front_floor(coords, page_seq):
    if page_seq != 1:
        return 0
    np_box = nameplate.nameplate_box(coords["words"], coords["width"], coords["height"])
    return np_box[1] + np_box[3] if np_box else 0


def _headline_spread(pi, coords, box, inside, floor, page_seq):
    """The headline's column and the one beside it (or, under a banner, every
    column the banner spans), from the dateline row on a front page down to
    SPREAD_BODY_LINES lines into the story that starts lowest, as an
    OCR-space box; or None, and the caller crops as before.

    ⚠️ Columns come from PageInk.column_bounds() (gutters, not rules): the
    Macon News of 21 June 1898 rules its columns too faintly for vrules() to
    see, and the first try took three columns as one. The headline's own
    column is judged on its own rows, where a banner crossing gutters widens
    it as it should; every OTHER column is judged on body rows below the
    headline, since display type crossing a gutter on the headline's rows
    widened the Cordele Dispatch's neighbour (26 April 1918) and the crop cut
    "MEMORIAL DA". ⚠️ The page-level gutter list was tried for columns and
    rejected: a 2-px paper run inside Macon's first column read as a gutter.
    The neighbour is the column to the right, or the left one when the
    headline is in the last column; one that reads as advertising, or whose
    story never starts, is passed over. No edge cuts display type
    (_no_cut)."""
    H = coords["height"]
    med = nameplate.page_median_height(coords["words"]) or 1
    per = pi.page.scale * pi.scale
    text_h = med * per
    min_col = pi.w * SPREAD_MIN_COL
    sb = tuple(int(v) for v in pi.from_ocr(box))
    sx, sy, sw, sh = sb
    own = pi.column_bounds(sb)
    if own is None or own[1] - own[0] < min_col:
        return None
    probe = max(4, int(text_h))
    body_y = min(pi.h - 1, sy + sh + int(6 * text_h))
    body_h = max(probe, min(int(20 * text_h), pi.h - body_y))

    def column_at(x):
        if x < 0 or x + probe >= pi.w:
            return None
        cb = pi.column_bounds((x, body_y, probe, body_h))
        return cb if cb and cb[1] - cb[0] >= min_col else None

    words = [(w[0] * per, w[1] * per, w[2] * per, w[3] * per, w[4]) for w in coords["words"]]
    floor_s = int(floor * per) if (page_seq == 1 and floor) else 0
    banner = own[1] - own[0] >= pi.w * SPREAD_BANNER

    def col_words(a, b, top_ocr):
        cb = pi.to_ocr((a, 0, b - a, pi.h))
        return nameplate.words_in(coords["words"], (cb[0], top_ocr, cb[2], H - top_ocr))

    if banner:
        options = [None]
    else:
        # step outward until a probe lands in a column: a first probe can
        # land in a gutter wider than itself, which is no column
        # step outward until a probe lands in the NEXT column: a probe in a
        # gutter reads as spanning both columns, which is no neighbour
        def first(xs, ok):
            for x in xs:
                cb = column_at(x)
                if cb and ok(cb):
                    return cb
            return None
        right = first(range(own[1] + probe, min(pi.w, own[1] + int(min_col)), probe),
                      lambda cb: cb[0] >= own[1] - 2)
        left = first(range(own[0] - 2 * probe, max(-1, own[0] - int(min_col)), -probe),
                     lambda cb: cb[1] <= own[0] + 2)

        # ⚠️ A page's columns are near-equal, so a neighbour much narrower than
        # the headline's own column has been split by a stray gutter (a run of
        # paper down a column, at x 1075 inside the Cordele Dispatch's second
        # column, 26 April 1918, which cut every line "from al"): it is
        # widened across the next gutter while it stays near the own width
        ow = own[1] - own[0]

        def widen(cb, step):
            for _ in range(3):
                if cb is None or cb[1] - cb[0] >= SPREAD_EVEN * ow:
                    break
                x = cb[1] + probe if step > 0 else cb[0] - 2 * probe
                if x < 0 or x + probe >= pi.w:
                    break
                nxt = pi.column_bounds((x, body_y, probe, body_h))
                if not nxt:
                    break
                grown = (cb[0], max(cb[1], nxt[1])) if step > 0 else (min(cb[0], nxt[0]), cb[1])
                if grown == cb or grown[1] - grown[0] > (2 - SPREAD_EVEN) * ow:
                    break
                cb = grown
            return cb
        right, left = widen(right, 1), widen(left, -1)
        options = [c for c in ((right, left) if own[1] < pi.w * 0.85 else (left, right)) if c]
    for nb in options:
        x0, x1 = own if nb is None else (min(own[0], nb[0]), max(own[1], nb[1]))
        # the top: on a front page the dateline row over the headline
        # ("ESTABLISHED 1884 ... TUESDAY JUNE 21 1898"), as his crop has it,
        # never above the nameplate; else the headline's own top less the
        # lane's margin. ⚠️ Small type only: a banner above the headline is
        # not a dateline (Cordele, 26 April 1918, "...R KEMMER")
        top_s = max(floor_s, sy - int(pi.h * LOOSE_H))
        if page_seq == 1:
            above = [w for w in words if x0 <= w[0] + w[2] / 2 < x1 and w[3] <= SPREAD_BODY_H * text_h * 1.5
                     and sy - 8 * text_h <= w[1] + w[3] < sy and w[1] >= floor_s]
            if above:
                top_s = max(floor_s, int(min(w[1] for w in above) - text_h))
        # ⚠️ 17 December 2026, his call: under a banner the crop starts at the
        # head of the page, masthead included. From the dateline row the
        # Atlanta Georgian of 28 September 1916 lost its masthead, date and
        # top banner.
        if nb is None and page_seq == 1:
            top_s = 0
        top = int(top_s / per)
        under = box[1] + box[3]
        if nb is None:
            # ⚠️ A banner over the page (three of the eight headline posts
            # measured on 5 October 2026) has no neighbour: its span is the
            # width, and each column under it is found on body rows
            ends, x = [], own[0] + probe
            while x < own[1] - probe:
                cb = column_at(x)
                if cb is None:
                    x += probe
                    continue
                ends.append(_story_start(col_words(cb[0], cb[1], under), med, under))
                x = cb[1] + probe
            ends = [e for e in ends if e is not None]
            if not ends:
                continue
        else:
            nwords = col_words(nb[0], nb[1], top)
            ends = [_story_start(col_words(own[0], own[1], box[1]), med, box[1]),
                    _story_start(nwords, med, top)]
            if None in ends:
                continue
        bottom = max(ends) + int(0.5 * med)
        if nb is not None:
            # ⚠️ The ad test reads only what the crop will show: read to the
            # foot of the page, the Macon News's second column met the
            # advertisements at its bottom and the neighbour was refused
            if len(ad_markers(ocr_text([w for w in nwords if w[1] < bottom]))) >= AD_MARKERS:
                continue
        # an edge column's outer side is the page margin and the film's edge:
        # stop a margin's width beyond the type instead
        bot_s = bottom * per
        pad = int(pi.w * LOOSE_W / 2)
        span = [w for w in words if x0 <= w[0] + w[2] / 2 < x1 and top_s <= w[1] < bot_s]
        if span:
            x0 = max(x0, int(min(w[0] for w in span)) - pad)
            x1 = min(x1, int(max(w[0] + w[2] for w in span)) + pad)
        cap = top_s + SPREAD_MAX_FRAC * H * per
        if nb is None:
            bot_s = min(bot_s, cap)      # the masthead may take the story lines
        # a word whose middle is inside the crop is never cut at a side: the
        # measured column edge can fall inside the real one ("from al",
        # Cordele Dispatch, 26 April 1918). Middles only, so this cannot creep
        # across a column the way the dateline row did
        for w in words:
            if top_s <= w[1] + w[3] / 2 < bot_s:
                cx = w[0] + w[2] / 2
                if x0 <= cx < x1:
                    x0, x1 = min(x0, int(w[0]) - 1), max(x1, int(w[0] + w[2]) + 1)
        x0, y0, x1, y1 = _no_cut((x0, top_s, x1, bot_s), words, SPREAD_BODY_H * text_h,
                                 max_y1=cap)
        # ⚠️ ...and then settled on the PIXELS, column strip by column strip
        # (_settle_bottom): the OCR often never read the display type a
        # bottom crosses, so the word rule cannot see it ("JEWISH DRIVE IS /
        # CONTINUED UNTIL", Griffin Daily News, 18 May 1926, and "BONDS BEING
        # SOLD HERE", Atlanta Georgian, 27 September 1918, were clipped)
        y1 = _settle_bottom(pi, int(x0), int(x1), int(y1), text_h, int(cap), int(min_col))
        if y1 <= sy + sh or (y1 - y0) / per > SPREAD_MAX_FRAC * H:
            continue
        return pi.to_ocr((int(x0), int(y0), int(x1 - x0), int(y1 - y0)))
    return None


# A picture box's alt describes the picture, his call the same morning
# ("describe the picture in the alt"): the headline lane's alt named the
# title alone, and the crop now shows a drawing a reader cannot see. The
# cartoon lane's shape (pictures.compose_alt): the description labelled as
# the model's, the printed caption labelled as transcribed.
PICBOX_PROMPT = (
    "The file {name} in this directory is a clipping from a Georgia newspaper "
    "printed in {year}: a boxed item with a printed title over a picture. "
    "Answer in exactly two lines, each beginning with its label.\n"
    "PICTURE: one or two plain sentences saying what the picture shows, for a "
    "reader who cannot see it: what is pictured, the setting, anything "
    "prominent in it. Describe only what is visible in the picture itself; do "
    "not repeat its title, and do not describe the type around it.\n"
    "CAPTION: the caption printed directly beneath the picture, exactly as "
    "printed, on this one line; write [illegible] for a word you cannot read; "
    "or NONE.\n"
    "Reply with those two lines and nothing else: no preamble, no commentary, "
    "no markdown. If the image is unreadable reply exactly CANNOT_READ."
)
PICBOX_LINE = re.compile(r"^\s*(PICTURE|CAPTION)\s*:\s*(.*?)\s*$", re.IGNORECASE | re.MULTILINE)


def parse_picbox(raw):
    """{"picture", "caption"} from the model's reply, or None."""
    found = {k.lower(): v for k, v in PICBOX_LINE.findall(raw or "")}
    picture = (found.get("picture") or "").strip()
    if not picture or picture.upper() == "NONE":
        return None
    caption = (found.get("caption") or "").strip().strip('"“”')
    if caption.upper() in ("NONE", "N/A"):
        caption = ""
    return {"picture": picture, "caption": caption}


# ⚠️ The description is VERIFIED before it is used, his call of 5 October 2026
# ("Add the verifier check before posting"; the cartoon lane the same day,
# "Add the same verifier to the cartoon lane", via verified_description()), after the first live one said "a
# small figure stands near the entrance" of the Jewish Alliance drawing: the
# only figure in it stands at the far left, in front of the side wing. The
# check is the one image_alt.py runs for Old Seoul and Holmes (a second call
# asked to LOCATE each claim, not to judge the writing; every rejected claim
# banned by name on the retry; two retries), with one change: a claim's
# PLACEMENT is part of the claim. image_alt.py judges presence only, which is
# blind to exactly this error, since the figure is there, just not where the
# description put it.
# ⚠️ An unverifiable description is REFUSED here, where image_alt.py ships it
# marked unverified: its alternative is a post with a bare citation, this
# lane's is one headline skipped among thousands, and a confident wrong
# sentence about a picture is the thing he asked to stop.
PICBOX_VERIFY_PROMPT = (
    "Look at the image {name}, a clipping from a Georgia newspaper printed in "
    "{year}. A description of the PICTURE in it appears at the end of this "
    "message. Your job is to LOCATE things in the picture, not to judge the "
    "writing.\n"
    "Take every concrete thing the description asserts: each object, person, "
    "structure, feature or number, together with WHERE the description places "
    "it or what it says it is next to or doing. For each one output exactly "
    "one line:\n"
    "FOUND | <the claim in a few words> | <where it is in the picture>\n"
    "ABSENT | <the claim in a few words> | <what is actually there instead>\n"
    "Rules:\n"
    "- Be strict. If you cannot point to it, it is ABSENT.\n"
    "- A thing that is present but not where the description places it, or "
    "not doing what it says, is ABSENT.\n"
    "- Look carefully at small and low-contrast details before calling them "
    "FOUND.\n"
    "- Judge presence and placement only, never wording, style or "
    "completeness. Skip claims about the medium itself (\"drawing\", "
    "\"photograph\").\n"
    "- Output only those lines and nothing else.\n"
    "Description: {desc}"
)
PICBOX_REDO = (
    "\nEarlier attempts at the PICTURE line asserted the following, and a check "
    "against the image could not find them where they were said to be:\n{bad}\n"
    "Write it again WITHOUT them. Do not mention any of these things again, in "
    "these words or in any others, and do not describe the same feature under "
    "a different name. Everything else may stay. A shorter description is the "
    "right answer here."
)
PICBOX_REDESCRIBE = 2          # image_alt.MAX_REDESCRIBE, for its reasons
_ABSENT = re.compile(r"^\s*ABSENT\s*\|\s*(.+?)\s*(?:\||$)", re.MULTILINE)
_FOUND = re.compile(r"^\s*FOUND\s*\|", re.MULTILINE)


def _braces(s):
    """A string made safe to sit inside a prompt template that is .format()ed."""
    return s.replace("{", "{{").replace("}", "}}")


def unsupported_claims(raw):
    """The ABSENT claims in a verifier's reply: [] when every claim was
    found, None when the reply carries no verdict lines at all. ⚠️ None is
    not []: a failed call and a clean check otherwise read the same."""
    if raw is None:
        return None
    absent = _ABSENT.findall(raw)
    if not absent and not _FOUND.search(raw):
        return None
    return absent


def _read_picbox(image_bytes, year, prompt, log):
    """One description call, parsed, guarded and capped, or None."""
    import pictures
    raw = transcribe.ask(image_bytes, year, prompt, log=log)
    if raw is None:
        return None
    r = parse_picbox(raw)
    if r is None:
        log(f"  (picture box reply unparseable: {raw[:80]!r})")
        return None
    if pictures.TOOL_TALK.search(r["picture"] + " " + r["caption"]):
        log(f"  (picture box reply reads as tool talk: {r['picture'][:80]!r})")
        return None
    for k, cap in (("picture", pictures.MAX_PICTURE_CHARS), ("caption", pictures.MAX_WORDS_CHARS)):
        if len(r[k]) > cap:
            r[k] = r[k][:cap].rsplit(" ", 1)[0] + "…"
    return r


def verified_description(image_bytes, year, r, reread, log=print, what="description"):
    """`r` (a reading carrying a "picture" line) once that line has passed the
    check against the image, or None. `reread(extra)` asks the model again
    with `extra` appended to its own prompt and returns a new reading or
    None. Shared by the picture box (describe_picture_box) and the cartoon
    lane (pictures.clip_cartoon), his call of 5 October 2026: see the comment
    above PICBOX_VERIFY_PROMPT for the check and why it refuses rather than
    ships an unverified description."""
    rejected = []
    for attempt in range(PICBOX_REDESCRIBE + 1):
        if r is None:
            break
        verdict = transcribe.ask(image_bytes, year,
                                 PICBOX_VERIFY_PROMPT.replace("{desc}", _braces(r["picture"])),
                                 log=log)
        bad = unsupported_claims(verdict)
        if bad is None:
            log(f"  ({what} could not be verified: refused)")
            return None
        if not bad:
            return r
        log(f"  ({what} failed verification: {'; '.join(bad)})")
        if attempt == PICBOX_REDESCRIBE:
            break
        rejected += [b for b in bad if b not in rejected]
        r = reread(_braces(PICBOX_REDO.format(bad="\n".join(f"- {b}" for b in rejected))))
    log(f"  ({what} dropped: could not be verified against the image)")
    return None


def describe_picture_box(image_bytes, year, log=print):
    """The model's description of a picture box, VERIFIED against the image,
    parsed and curled, or None. Only the PICTURE line is verified: the
    caption is a transcription of printed type, not a claim about what is
    shown."""
    import pictures
    r = _read_picbox(image_bytes, year, PICBOX_PROMPT, log)
    if r is None:                                   # one more try, as before
        r = _read_picbox(image_bytes, year, PICBOX_PROMPT, log)
    r = verified_description(image_bytes, year, r,
                             lambda extra: _read_picbox(image_bytes, year, PICBOX_PROMPT + extra, log),
                             log=log, what="picture box description")
    return None if r is None else {k: pictures.curl(v) for k, v in r.items()}


def picture_alt_tail(pb):
    """What a picture box adds after the headline's own alt sentence: the
    description, labelled as the model's, then the caption, labelled as
    transcribed."""
    import pictures
    tail = f" {pictures.PREFIX_DESCRIBED}, the picture beneath it: {pb['picture'].rstrip('.')}."
    if pb.get("caption"):
        tail += f" {transcribe.PREFIX}, the caption reads: “{pb['caption']}”"
    return tail


def headline_closure_margins(c, page):
    """ADVISORY ONLY, mirroring closure_margins() below but for the headline
    item's own down-walk (items.box_with_deck): why did it stop growing the
    item past its heading and deck lines? `None` if there is no headline
    item on this page at all -- nothing for a caller to have asked about."""
    diagnostics = {}
    chosen = _headline_item(c, page, diagnostics=diagnostics)
    if chosen is None:
        return None
    return diagnostics


def strong_ad_markers(text):
    return {t for t in set(tokens(text)) if t in STRONG_AD}


def _check_transcription(words, what, ad_limit=2):
    """Refuses a transcription that is not a `what`; returns the sensitive
    vocabulary it carries, for the caller to turn into a REVIEW."""
    plain = [t for t in tokens(words) if t != "illegible"]
    if len(plain) < 3 or sum(1 for t in plain if len(t) >= 4) < 3:
        raise npc.Refused(f"transcription too short or too broken to be a {what}: {words!r}")
    if words.count("[illegible]") > len(plain) // 2:
        raise npc.Refused(f"transcription mostly illegible: {words!r}")
    # ⚠️ A headline with ONE unread word is not a headline a reader can
    # read: "U. S. TO [illegible] COMM[illegible] CAPITAL WOULD" passed the
    # half rule and reached the feed preview on 11 September 2026. An
    # article is a paragraph and keeps the half rule.
    if what == "headline" and "[illegible]" in words:
        raise npc.Refused(f"headline transcription has an unread word: {words!r}")
    if len(ad_markers(words)) >= ad_limit or strong_ad_markers(words):
        raise npc.Refused(f"transcription reads as an advertisement: {words!r}")
    return vocabulary_hits(words)


def _fold(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())


DAYS = r"(?:MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY|SATURDAY|SUNDAY)"
MONTHS = r"(?:JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER)"
DATELINE = re.compile(rf"\bGA\.?,?\s+{DAYS}\b|\b{DAYS}\s*(?:MORNING|EVENING)?,?\s+{MONTHS}\b", re.IGNORECASE)


def _refuse_own_title(words, meta, what):
    """A headline crop that carries the paper's own name has taken the
    nameplate: on the Americus Times-Recorder of 9 June 1915 a skyline
    headline above the masthead made the OCR band end above the real
    nameplate, and the "headline" beneath it read AMERICUS TIMES-RECORDER
    CITY EDITION. The geometry now stops at a taller line; this is the
    belt, on the words a reader would be given."""
    title = _fold(meta.get("title"))
    if len(title) >= 6 and title in _fold(words):
        raise npc.Refused(f"the {what} crop carries the paper's own name: {words[:80]!r}")
    # ⚠️ Whole-title containment slept through "AND NEWS LANTA, GA.,
    # WEDNESDAY, JULY" on the Atlanta Georgian and News (11 September 2026):
    # a crop that takes the FOOT of a nameplate carries a fragment of the
    # name, never the whole. Two belts: any two consecutive words of the
    # title appearing consecutively in the transcription, and a dateline
    # (GA. before a weekday, or a weekday before a month), which no headline
    # carries and every nameplate's underline does.
    tt = [t for t in re.findall(r"[a-z]+", (meta.get("title") or "").lower()) if t != "the"]
    wt = re.findall(r"[a-z]+", words.lower())
    pairs = {(a, b) for a, b in zip(tt, tt[1:]) if len(a) + len(b) >= 6}
    if any((a, b) in pairs for a, b in zip(wt, wt[1:])):
        raise npc.Refused(f"the {what} crop carries part of the paper's own name: {words[:80]!r}")
    if DATELINE.search(words):
        raise npc.Refused(f"the {what} crop carries a dateline: {words[:80]!r}")


# ⚠️ The article lane's ad test, 25 September 2026, his ask ("Build the article
# test"). An article must carry a story's own shape, never merely lack an
# advertisement's words: the Pearline soap copy and the grocers' cards that
# held the lane on 11 September sell nothing by name until their last line.
# A wire or out-of-town story opens its first paragraph with a dateline
# ("Jackson, Oct. 8—", "WASHINGTON, Dec. 8.—", "BERNE (Via Paris), Nov.
# 24.—") or a wire credit ("By Associated Press"); no advertisement does.
# Measured on 30 front pages of dailies that day: the crops that reached a
# transcription were four advertisements (Poole's groceries 1904, G. W.
# Clark's cabbage and picnic goods 1888 twice, Royal baking powder 1903), a
# headline with its decks and no paragraph, a crop spanning three stories,
# and two stories. Only the two stories carry a dateline.
# ⚠️ The cost is every LOCAL story, which has none: "The mayor said
# yesterday" is refused. That is the price of positive evidence, and it is
# his to change, not a bug.
# ⚠️ TWO dated datelines is two stories in one crop (Atlanta Georgian, 27
# November 1918: BERNE and NEW YORK, with a third headline between), so it
# is refused too.
# ⚠️ A place and a dash with no date ("Washington—After consideration")
# counts only when the text carries NO advertising word, since "Remember—We
# have the goods" has the same shape.
_MON = (r"(?:Jan|Feb|Mar|Apr|Aug|Sept?|Oct|Nov|Dec)\.?"
        r"|(?:January|February|March|April|May|June|July|August|September|October|November|December)")
_DASH = r"\s*[.,]?\s*(?:[—–]|--?)"
_PLACE = r"[A-Z][A-Za-z'’.]+(?:[ -][A-Z][A-Za-z'’.]+){0,2}"
STORY_DATED = re.compile(rf"\b{_PLACE}(?:\s*\([^)]{{2,30}}\))?,(?:\s*[A-Z][A-Za-z.]{{1,12}},)?"
                         rf"\s*(?:{_MON})\s*\d{{1,2}}{_DASH}")
# "JACKSON, Ky.—" (Atlanta Georgian 1909): a place and its state, no date
# ⚠️ A real dash only, never a lone hyphen: a word broken at the line's end
# reads the same ("Casimeres, Suit-" in G. J. Peacock's clothing ad,
# Columbus Enquirer 21 April 1882, and "Colonel Preston, Al-").
STORY_STATE = re.compile(rf"\b{_PLACE},\s*[A-Z][a-z]{{1,5}}\.?\s*(?:[—–]|--)")
STORY_BARE = re.compile(rf"(?:^|[.!?”\"]\s+){_PLACE}{_DASH}\s*[A-Z“\"]")
STORY_WIRE = re.compile(r"\b(?:By|\(By)\s+(?:the\s+)?(?:Associated|United)\s+Press\b"
                        r"|\((?:UP|AP|INS|A\.\s?P\.|U\.\s?P\.)\)"
                        r"|\bInternational News Service\b|\bSpecial\s+(?:to|Dispatch)\b|\(Special\.?\)",
                        re.IGNORECASE)


def story_shape(words):
    """None if the transcription opens a story the way a news story does,
    else the reason it does not. See the comment above STORY_DATED."""
    dated = STORY_DATED.findall(words or "")
    dated += [m for m in STORY_STATE.findall(words or "") if not any(m in d or d in m for d in dated)]
    if len(dated) > 1:
        return f"two datelines, two stories in one crop: {dated}"
    if dated or STORY_WIRE.search(words or ""):
        return None
    if STORY_BARE.search(words or "") and not ad_markers(words):
        return None
    return "no dateline or wire credit: nothing says this is a story"


def _drop_furniture(text, meta):
    """A spread's transcribed headlines without the page's furniture: an item
    carrying a dateline, or two consecutive words of the paper's own title,
    is dropped. The prompt asks the model to leave the dateline out and it
    did not always (Griffin Daily News, 18 May 1926), and the crop takes the
    dateline row on purpose, so _refuse_own_title() would refuse the post
    for a line the alt should simply not carry; the chosen headline's own
    words have already passed that check."""
    tt = [t for t in re.findall(r"[a-z]+", (meta.get("title") or "").lower()) if t != "the"]
    pairs = {(a, b) for a, b in zip(tt, tt[1:]) if len(a) + len(b) >= 6}
    keep = []
    for item in re.split(r"(?<=[.!?”])\s+", text.strip()):
        wt = re.findall(r"[a-z]+", item.lower())
        if DATELINE.search(item) or any((a, b) in pairs for a, b in zip(wt, wt[1:])):
            continue
        keep.append(item)
    return " ".join(keep).strip()


def clip_headline(lccn, date, ed=1, seq=None, log=print):
    meta = _meta(lccn, date, "headline")
    page = choose_page(lccn, date, ed, seq)
    c = page.coords()
    chosen = _headline_item(c, page)
    if chosen is None:
        raise npc.Refused("no headline item below the nameplate")
    box, inside = chosen
    verdict, page_hits = _verdict("headline", lccn, date, inside, c["words"], True)
    if box[3] < 0.015 * c["height"]:
        raise npc.Refused("headline item too small")
    if box[3] > HEADLINE_MAX_FRAC * c["height"]:
        raise npc.Refused(f"headline item too deep ({box[3] / c['height']:.0%} of the page)")
    # ⚠️ The words come from the TIGHT crop and the picture is the loose one:
    # transcribing the loose crop put the story's first line into the
    # headline's alt ("...IS REPORT HUNTSVILLE, Ala., April 26.").
    _, tight = _fetch(page, box)
    words = transcribe.transcribe(tight, date[:4], log=log, prompt=transcribe.HEADLINE_PROMPT)
    if not words:
        raise npc.Refused("headline could not be transcribed")
    # A headline over a picture in a printed box takes the box (see
    # _picture_box), and the page gate then reads every word the reader
    # will be shown, not the headline's alone.
    pbox = _picture_box(rules.PageInk(page), c, box)
    if pbox:
        verdict, page_hits = _verdict("headline", lccn, date, nameplate.words_in(c["words"], pbox),
                                      c["words"], True)
        image_box, data = _fetch(page, _loosen(pbox, c, BOX_MARGIN_W, BOX_MARGIN_H))
    spread = None
    if not pbox:
        # the headline's column and the one beside it, or a banner's span
        # (see _headline_spread); none found, and the lane crops as before
        floor = 0
        if page.seq == 1:
            np_box = nameplate.nameplate_box(c["words"], c["width"], c["height"])
            if np_box:
                floor = np_box[1] + np_box[3]
        inside = nameplate.words_in(c["words"], box)
        if HEADLINE_SPREAD:
            spread = _headline_spread(rules.PageInk(page), c, box, inside, floor, page.seq)
    try:
        hits = _check_transcription(words, "headline")
    except npc.Refused as e:
        # ⚠️ With a spread the alt reads every headline in the crop, so a
        # chosen headline whose tight crop reads short ("FRENCH DESTROY.",
        # Cordele Dispatch, 26 April 1918) is no reason to refuse; every
        # other refusal of the chosen headline stands
        if not (spread and "too short" in str(e)):
            raise
        hits = vocabulary_hits(words)
    _refuse_own_title(words, meta, "headline")
    if not pbox:
        if spread:
            verdict, page_hits = _verdict("headline", lccn, date,
                                          nameplate.words_in(c["words"], spread), c["words"], True)
            image_box, data = _fetch(page, spread, width=SPREAD_WIDTH)
        else:
            floor = _front_floor(c, page.seq)
            spread = _columns_picture(rules.PageInk(page), c, box, box[1] + box[3], floor, page.seq)
            if spread:
                verdict, page_hits = _verdict("headline", lccn, date,
                                              nameplate.words_in(c["words"], spread), c["words"], True)
                image_box, data = _fetch(page, spread, width=SPREAD_WIDTH)
            else:
                image_box, data = _fetch(page, _loosen(box, c, LOOSE_W, LOOSE_H))
    if hits:
        verdict = _review(verdict, f"the transcribed headline carries {sorted(hits)}")
    if spread:
        # the alt reads every headline the crop shows, not the one the lane
        # chose; a spread whose headlines cannot be read posts nothing
        all_words = transcribe.transcribe(data, date[:4], log=log, prompt=transcribe.SPREAD_PROMPT,
                                          max_chars=SPREAD_MAX_CHARS)
        all_words = _drop_furniture(all_words or "", meta)
        if not all_words:
            raise npc.Refused("the spread's headlines could not be transcribed")
        more = vocabulary_hits(all_words)
        if more:
            verdict = _review(verdict, f"the transcribed headlines carry {sorted(more)}")
        words = all_words
    extra = None
    if pbox:
        # the crop shows a picture, so the alt says what it shows (his call,
        # 5 October 2026); a picture box the model could not describe is
        # refused, never posted with the title alone
        described = describe_picture_box(data, date[:4], log=log)
        if not described:
            raise npc.Refused("picture box could not be described")
        extra = {"picture_box": described}
        cap_hits = vocabulary_hits(described["caption"])
        if cap_hits:
            verdict = _review(verdict, f"the picture's caption carries {sorted(cap_hits)}")
    if spread:
        extra = dict(extra or {}, spread=True)
    return _result("headline", page, meta, date, ed, spread or box, image_box, data,
                   verdict, page_hits, _curl(words), True, extra)


ARTICLE_LINES = 10       # lines of the paragraph, at most (14 ran a fifth of the page)
ARTICLE_MAX_FRAC = 0.22
# ⚠️ 25 September 2026: a crop wider than this is a banner stack or two
# stories, never a headline and its first paragraph. Measured over the 24
# crops of that day's two samples: one story runs 0.06 to 0.23 of the page's
# width; the Cordele Dispatch's banner stack of 16 January 1924 was 0.68 and
# reached POSTABLE (a dateline from the story under it), the Griffin Daily
# News's ad-and-story 0.59, the Augusta Herald's two stories and a photograph
# 0.40. Checked in the geometry, so it costs no model call.
ARTICLE_MAX_WIDTH = 0.30
TIGHT_GAP = 0.6          # lines closer than this (in body heights) are one paragraph
INDENT = 1.2             # a line starting this far right of the others begins a new one


def _lines(rows, med):
    """Merge the sub-rows rows_of() makes of one printed line (a wrapped
    word's box sits lower than its neighbours' and becomes a row of one)
    into lines: a row whose top is above the previous line's bottom joins
    it. Returns [(top, bottom, left, words)]."""
    out = []
    for rw in rows:
        top = min(w[1] for w in rw); bot = max(w[1] + w[3] for w in rw); left = min(w[0] for w in rw)
        if out and top < out[-1][1] - 0.2 * med:
            t, b, l, ws = out[-1]
            out[-1] = (min(t, top), max(b, bot), min(l, left), ws + list(rw))
        else:
            out.append((top, bot, left, list(rw)))
    return out


COLUMN_CLEAR = 0.02      # a gutter this clear down the paragraph's rows is a column's edge
COLUMN_RULE = 0.8        # ...and a pixel column this dark is a printed column rule


def _one_column(page, c, hbox, inside, ch):
    """The headline item's box narrowed to the ONE column its headline sits
    in, measured down the rows where its first paragraph will be.

    ⚠️ 25 September 2026. The snapped headline box can run a column wide:
    on the Brunswick News of 2 February 1920 "STEAMER IS WRECK OFF GEORGIA
    COAST" came with half the next column's story, and on the Macon
    Telegraph of 24 October 1898 "LION'S LOW GROWLING" with "SAMPSON DID NOT
    BITE EASILY" beside it. Measured there, a gutter reads 0.0 dark down the
    paragraph and a printed rule 0.8 or more; a word space inside one column
    never stays clear for a whole paragraph. A headline whose OWN words
    straddle such an edge is set over two stories (the Cordele Dispatch of
    16 January 1924, "Downs Succeeds Former President Winburn" over "JACK
    FROST" and "FREIGHT TRAFFIC") and is refused."""
    pi = rules.PageInk(page)
    per = pi.page.scale * pi.scale
    hbot = hbox[1] + hbox[3]
    y0 = pi.y_small(hbot)
    y1 = pi.y_small(min(c["height"], hbot + ARTICLE_MAX_FRAC * ch))
    cols = pi.col_dark_in(y0, max(y0 + 1, y1))
    xa, xb = hbox[0] + 0.05 * hbox[2], hbox[0] + 0.95 * hbox[2]
    walls = []
    for g0, g1 in pi.gutters():
        x = (g0 + g1) / 2.0 / per
        seg = cols[g0:g1] or [0.5]
        if xa < x < xb and (min(seg) <= COLUMN_CLEAR or max(seg) >= COLUMN_RULE):
            walls.append(x)
    if not walls:
        return hbox
    med = nameplate.page_median_height(c["words"]) or 1
    head = [w for w in inside if w[3] >= 1.6 * med]
    if any(w[0] + 0.1 * w[2] < x < w[0] + 0.9 * w[2] for w in head for x in walls):
        raise npc.Refused("the headline is set across two columns: more than one story below it")
    # The headline's own column is the one holding its first word in
    # reading order: the leftmost word of its first row. A neighbour's
    # headline the OCR set on the same row ("STEAMER IS | Requests") lies
    # in another column and is left out.
    top = min(w[1] for w in head) if head else hbox[1]
    first = min((w for w in head if w[1] <= top + 0.5 * max(w[3] for w in head)),
                key=lambda w: w[0], default=None)
    anchor = first[0] + first[2] / 2.0 if first else hbox[0] + hbox[2] / 2.0
    edges = [hbox[0]] + sorted(walls) + [hbox[0] + hbox[2]]
    for a, z in zip(edges, edges[1:]):
        if a <= anchor <= z:
            return (int(a), hbox[1], int(z - a), hbox[3])
    return hbox


def _article_span(c, page, diagnostics=None, max_lines=None, max_frac=None):
    """The headline item's box plus the row range of its first paragraph, as
    clip_article() builds it -- factored out so crop_closure_check.py can
    re-derive just the geometry, with `diagnostics` on, without spending a
    model call (the same reasoning closure_margins() below has for block_
    around). Raises npc.Refused exactly as clip_article() would when there
    is nothing to find. Returns (hbox, box).

    ⚠️ Decks and body are told apart by SPACING, not size. On the Macon
    Telegraph of 15 January 1897 the decks are bold body-height lines set
    two ems apart, and the paragraph is lines of the same height set tight;
    a height rule ended the crop inside the decks. So: everything under the
    headline down to the first run of three tight lines is furniture and
    is kept; the run is the paragraph; it ends at the next indented line
    (a new paragraph), a wider gap, or ARTICLE_LINES.

    `diagnostics`, filled the same way block_around's own is (at the SAME
    break this already takes, never reconstructed): only "gap" -- the
    paragraph's own closing line spacing, TIGHT_GAP*med -- carries a ratio
    worth comparing to a floor. "indent" (the next paragraph starting),
    "cap" (ARTICLE_MAX_FRAC) and "row-count-cap" (ARTICLE_LINES) are
    confident, structural stops, exactly as their namesakes are for
    block_around."""
    def _note(reason, ratio=None, text=None):
        if diagnostics is not None:
            diagnostics["bottom"] = None if reason is None else \
                {"reason": reason, "ratio": ratio, "text": text}

    max_lines = max_lines or ARTICLE_LINES
    max_frac = max_frac or ARTICLE_MAX_FRAC
    chosen = _headline_item(c, page, max_width=ARTICLE_MAX_WIDTH)
    if chosen is None:
        raise npc.Refused("no headline item below the nameplate")
    hbox, inside = chosen
    ch = c["height"]
    # ⚠️ The depth caps count from the first headline line the OCR READ, not
    # from a top line _display_above() added from the pixels: counted from
    # the new top, "WARSHIPS ORDERED" ate the paragraph's allowance and the
    # Atlanta Georgian of 6 December 1909 was refused for a paragraph under
    # three lines.
    med0 = nameplate.page_median_height(c["words"]) or 1
    read_top = min((w[1] for w in inside if w[3] >= 1.6 * med0), default=hbox[1])
    read_top = max(hbox[1], read_top)
    if hbox[1] + hbox[3] - read_top > HEADLINE_MAX_FRAC * ch:
        raise npc.Refused("headline item too deep")
    if hbox[2] > ARTICLE_MAX_WIDTH * c["width"]:
        raise npc.Refused(f"article item too wide ({hbox[2] / c['width']:.0%} of the page): "
                          "a banner stack or more than one story")
    med = nameplate.page_median_height(c["words"]) or 1
    hbox = _one_column(page, c, hbox, inside, ch)
    x0, x1 = hbox[0], hbox[0] + hbox[2]
    hbot = hbox[1] + hbox[3]
    below = [w for w in c["words"] if x0 <= w[0] + w[2] / 2.0 < x1 and w[1] >= hbot - med]
    lines = [ln for ln in _lines(_rows(below), med) if ln[0] >= hbot - med]
    if len(lines) < 4:
        raise npc.Refused("no paragraph of body text under the headline")
    gaps = [lines[0][0] - hbot] + [lines[i][0] - lines[i - 1][1] for i in range(1, len(lines))]
    tight = lambda i: gaps[i] < TIGHT_GAP * med
    # the paragraph starts at the first line followed by two tight lines
    start = None
    for i in range(len(lines) - 2):
        if tight(i + 1) and tight(i + 2) and max(w[3] for w in lines[i][3]) < 1.6 * med:
            start = i
            break
        if lines[i][0] - hbot > max_frac * ch:
            break
    if start is None:
        raise npc.Refused("no paragraph of body text under the headline")
    lefts = sorted(ln[2] for ln in lines[start:start + 12])
    left_mode = lefts[len(lefts) // 2]
    end = start
    for i in range(start + 1, len(lines)):
        if not tight(i):
            ratio = (gaps[i] - TIGHT_GAP * med) / (TIGHT_GAP * med)
            _note("gap", ratio, ocr_text(lines[i][3]))
            break
        if i - start >= 2 and lines[i][2] > left_mode + INDENT * med:
            _note("indent", None, ocr_text(lines[i][3]))
            break                               # an indented line: the next paragraph
        if lines[i][1] - read_top > max_frac * ch:
            _note("cap")
            break
        end = i
        if end - start + 1 >= max_lines:
            _note("row-count-cap")
            break
    else:
        _note(None)      # ran out of lines on the page; nothing outside
    if end - start + 1 < 3:
        raise npc.Refused("paragraph under the headline is under three lines")
    bottom = lines[end][1]
    box = (hbox[0], hbox[1], hbox[2], int(bottom + 0.6 * med) - hbox[1])
    return hbox, box


def article_closure_margins(c, page):
    """ADVISORY ONLY, mirroring closure_margins() below but for the article
    lane's own paragraph-closing loop (_article_span). `None` if there is
    no article to be had on this page at all -- nothing for a caller to
    have asked about (the same npc.Refused cases _article_span itself
    raises)."""
    diagnostics = {}
    try:
        _article_span(c, page, diagnostics=diagnostics)
    except npc.Refused:
        return None
    return diagnostics


# _to_column_edges(): the article's TRANSCRIPTION crop reaches its column's
# gutters. 5 October 2026, on the first article post (the Cordele Dispatch of
# 31 March 1920): the alt read "CANDIDATE FO PRESIDENCY Y ... Willia McAdoo"
# because the box's width is the headline's OCR word boxes, the OCR read
# nothing for "FOR" or "YET", and the body under it inherited an edge at
# 18018 with the column's gutter at 18737 and its words running to 18440.
# The posted picture was whole, only because the loose crop's margin covered
# the gap; the model reads the tight one. So the tight crop is widened, each
# side to the nearest page gutter within COLUMN_REACH of the page's width,
# and only where that gutter is clear (or a printed rule) down the article's
# own rows, the test _one_column() already trusts. The posted crop is not
# changed. A gutter is a column's edge, so this never reaches into the
# neighbouring story.
COLUMN_REACH = 0.06      # 0.036 of the page measured on the Cordele page


def _to_column_edges(page, c, box):
    """`box` widened, each side to the nearest clear gutter within
    COLUMN_REACH, for the transcription crop only."""
    pi = rules.PageInk(page)
    per = pi.page.scale * pi.scale
    y0 = pi.y_small(box[1])
    cols = pi.col_dark_in(y0, max(y0 + 1, pi.y_small(box[1] + box[3])))
    x0, x1 = box[0], box[0] + box[2]
    reach = COLUMN_REACH * c["width"]
    left, right = x0, x1
    for g0, g1 in pi.gutters():
        x = (g0 + g1) / 2.0 / per
        seg = cols[g0:g1] or [0.5]
        if not (min(seg) <= COLUMN_CLEAR or max(seg) >= COLUMN_RULE):
            continue
        if x1 < x <= x1 + reach and (right == x1 or x < right):
            right = x
        if x0 - reach <= x < x0 and (left == x0 or x > left):
            left = x
    return (int(left), box[1], int(right - left), box[3])


# _article_picture(): the POSTED article crop, looser than the transcribed
# one. 9 October 2026, his call on two held Savannah Morning News crops
# ("the other two crops are too tight", then "loosen the article crops"):
# "SEVENTEEN KILL" (27 December 1903) was cut at the right because the box's
# width is the headline's OCR words and the OCR read nothing for "ED"; "A
# VALLEY OF DEATH" (3 June 1889) stopped at ARTICLE_LINES mid-sentence, and
# the margin showed half a line of the next. So the picture takes the
# column (_to_column_edges, already trusted for the transcription) plus the
# LOOSE_W margin, runs to the paragraph's own end under the looser
# ARTICLE_SHOW_* caps, then ARTICLE_TAIL whole lines more, and ends between
# two lines. The alt still reads the ARTICLE_LINES paragraph, which keeps the
# transcription under transcribe.MAX_CHARS. Rejected the same day, rendered
# on six pages: the headline lane's two-column spread, which on the
# Cordele Dispatch of 31 March 1920 took half the front page under its
# banner and on two pages found no spread at all.
ARTICLE_SHOW_LINES = 20  # the paragraph the picture shows, at most
ARTICLE_SHOW_FRAC = 0.40
ARTICLE_TAIL = 3         # whole lines of the story shown past it
ARTICLE_TAIL_REACH = 4   # ...and up to this many more when they close the story
ARTICLE_HEAD_TYPE = 2.2  # a line this many text heights tall is the next item's heading


def _article_picture(page, c, hbox, box):
    """The posted crop of an article: OCR-space (x, y, w, h)."""
    W, H = c["width"], c["height"]
    med = nameplate.page_median_height(c["words"]) or 1
    try:
        _, shown = _article_span(c, page, max_lines=ARTICLE_SHOW_LINES,
                                 max_frac=ARTICLE_SHOW_FRAC)
    except npc.Refused:
        shown = box
    if shown[1] + shown[3] < box[1] + box[3]:
        shown = box
    x0 = min(box[0], hbox[0])
    wide = (x0, box[1], max(box[0] + box[2], hbox[0] + hbox[2]) - x0, box[3])
    col = _to_column_edges(page, c, wide)
    cx0, cx1 = col[0], col[0] + col[2]
    pend = shown[1] + shown[3]
    below = [w for w in c["words"] if cx0 <= w[0] + w[2] / 2.0 < cx1 and w[1] >= pend - 0.3 * med]
    lines = [ln for ln in _lines(_rows(below), med) if ln[0] >= pend - 0.3 * med]
    y1 = pend
    if lines:
        # ⚠️ 22 October 2026, his call ("too tight") on the Atlanta Georgian's
        # Southern League box score of 1 September 1917: three lines stopped
        # on the pitchers' line with the umpires and "Only Games today." still
        # to come. When the next item's heading (display type) is within
        # ARTICLE_TAIL_REACH lines past the tail, the crop runs on to just
        # above it, so a short story or a section ends whole. Further off,
        # the tail is unchanged. ⚠️ Judged on the MEDIAN WORD's height, not
        # the line's: a line merged across two sub-columns spans more than
        # one row of body type and read as a heading on the Banner-Herald of
        # 17 January 1927, running the crop into the story beside it.
        n = min(ARTICLE_TAIL, len(lines))
        for k in range(ARTICLE_TAIL, min(len(lines), ARTICLE_TAIL + ARTICLE_TAIL_REACH + 1)):
            hs = sorted(w[3] for w in lines[k][3])
            if hs[len(hs) // 2] >= ARTICLE_HEAD_TYPE * med:
                n = k
                break
        last = lines[n - 1]
        y1 = last[1] + 0.5 * med
        if len(lines) > n and lines[n][0] < y1:
            y1 = (last[1] + lines[n][0]) / 2.0     # end between two lines
    mx = int(W * LOOSE_W)
    x0, x1 = max(0, int(cx0) - mx), min(W, int(cx1) + mx)
    y0 = max(0, box[1] - int(H * LOOSE_H))
    y1 = min(H, int(y1))
    return (x0, y0, x1 - x0, y1 - y0)


def clip_article(lccn, date, ed=1, seq=None, log=print):
    """The headline item plus its first paragraph. His ask, 11 September
    2026: "a headline and first graf." See _article_span() above for how
    the paragraph itself is found and closed."""
    meta = _meta(lccn, date, "article")
    page = choose_page(lccn, date, ed, seq)
    c = page.coords()
    hbox, box = _article_span(c, page)
    words_in = nameplate.words_in(c["words"], box)
    verdict, page_hits = _verdict("article", lccn, date, words_in, c["words"], True)
    _, tight = _fetch(page, _to_column_edges(page, c, box))
    words = transcribe.transcribe(tight, date[:4], log=log)
    if not words:
        raise npc.Refused("article could not be transcribed")
    picture = _article_picture(page, c, hbox, box)
    wide = _columns_picture(rules.PageInk(page), c, box, picture[1] + picture[3],
                            _front_floor(c, page.seq), page.seq)
    if wide:
        image_box, data = _fetch(page, wide, width=SPREAD_WIDTH)
    else:
        image_box, data = _fetch(page, picture)
    # ⚠️ Four markers for an article, not two: a news paragraph on the British
    # Order in Council "shutting off German trade" carried "trade" and
    # "orders" and was refused as an advertisement at two.
    hits = _check_transcription(words, "article", ad_limit=4)
    _refuse_own_title(words, meta, "article")
    shape = story_shape(words)
    if shape:
        raise npc.Refused(f"article: {shape}: {words[:80]!r}")
    if hits:
        verdict = _review(verdict, f"the transcribed article carries {sorted(hits)}")
    extra = None
    if wide:
        # ⚠️ The neighbours are now on show, so they are gated and read like a
        # spread's: the OCR cannot read display type, and a headline in the
        # next column would otherwise go out unread. The alt names them.
        verdict2, page_hits = _verdict("article", lccn, date,
                                       nameplate.words_in(c["words"], wide), c["words"], True)
        if not verdict2.postable and verdict.postable:
            verdict = verdict2
        others = transcribe.transcribe(data, date[:4], log=log, prompt=transcribe.SPREAD_PROMPT,
                                       max_chars=SPREAD_MAX_CHARS)
        others = _drop_furniture(others or "", meta)
        if not others:
            raise npc.Refused("the neighbouring headlines could not be transcribed")
        more = vocabulary_hits(others)
        if more:
            verdict = _review(verdict, f"the transcribed headlines carry {sorted(more)}")
        extra = {"others": _curl(others)}
    return _result("article", page, meta, date, ed, wide or box, image_box, data,
                   verdict, page_hits, _curl(words), True, extra)


BOX_MARGIN_W = 0.012     # a boxed advertisement's crop: paper beyond its
BOX_MARGIN_H = 0.008     # border, of the page's width and of its height


def ad_box(pi, coords, seed):
    """The printed border enclosing `seed`, as an OCR-space box, or None:
    rules.PageInk.border_box() with the page's text height read off the
    OCR. A box shallower than MIN_BLOCK_FRAC is a boxed notice, not an
    advertisement crop, and is left to block_around like everything
    else. Shared by clip_ad() and crop_closure_check.py, so the audit
    asks the same question the poster did."""
    med = nameplate.page_median_height(coords["words"]) or 1
    x0 = min(w[0] for w in seed); x1 = max(w[0] + w[2] for w in seed)
    y0 = min(w[1] for w in seed); y1 = max(w[1] + w[3] for w in seed)
    per = pi.page.scale * pi.scale                    # small px per OCR unit
    text_h = med * per
    words = [(w[0] * per, w[1] * per, w[2] * per, w[3] * per, w[4]) for w in coords["words"]]
    b = pi.border_box(pi.from_ocr((x0, y0, x1 - x0, y1 - y0)), text_h, words)
    if b is None:
        return None
    box = pi.to_ocr((b[0], b[1], b[2] - b[0], b[3] - b[1]))
    if box[3] < MIN_BLOCK_FRAC * coords["height"]:
        return None
    return box


COLUMN_END_MARKS = ".!?,;:\u201d\""   # column_text(): a column already ending
                                      # in one of these takes no period
COLUMN_SPAN = 0.95       # column_text(): a vertical rule is a column
                         # boundary for a band when it spans this much of
                         # the band's own TEXT -- from the top of its first
                         # line to the bottom of its last -- rather than of
                         # the band, which runs rule to rule and includes
                         # the white above and below the type a column rule
                         # is not obliged to reach into
COLUMN_CROSS = 0.25      # ...and no word of the band crosses it by more than
                         # this of the text height on its narrower side. ⚠️
                         # Measured on the Tanner advertisement, where the
                         # words genuinely spanning the rule (the heading's
                         # "MERCANTILE", the closing line's "anything")
                         # overlap it by 122.7, 50.6 and 35.8 px against a
                         # 14.2-px text height, while the body columns' own
                         # boxes touch it by 1.9, 0.5 and 0.0. A bare "does
                         # any box cross it" test therefore vetoed the real
                         # split on one word's half-pixel of box slop
COLUMN_LINE = 0.5        # ...and words are gathered into lines when their
                         # vertical centres are within this of the text
                         # height of the last word's, a chain along the line
COLUMN_MIN_ROWS = 2      # a band shallower than this many text heights holds
                         # no line worth splitting into columns


def column_text(pi, coords, box, is_rule=None):
    """The words inside `box` in READING order: the box's own interior rules
    split it into BANDS, a band's own column rules split it into COLUMNS, and
    each column is read top to bottom before the next is begun.

    His instruction, 22 September 2026, on the Tanner Mercantile advertisement
    (Douglas Enterprise, 13 July 1907), whose alt text read "Best Patent Flour
    Furniture At Lowest Prices is literally loaded with all grades": a boxed
    advertisement is one item but not one column, and ocr_text()'s page-wide
    rows interleave its columns line by line. That ad is a full-width heading,
    a two-column body and a full-width closing line, and it now reads through
    in order.

    ⚠️ **Bands come from the printed rules, not from gaps between lines.** On
    that ad the gap under the heading is 1.9 text heights and the widest gap
    INSIDE the body is 1.8, so no threshold separates them; the rule under
    "Douglas, Georgia." does. `is_rule` is rules.PageInk.rule_finder()'s
    callable (built here when not passed), so a band boundary is exactly what
    border_box() walked to when it closed the box.

    ⚠️ **Columns come from the printed rules too, and for a sharper reason:
    there is no gap to find.** The body's two columns are set hard against
    their rule -- measured, the left column's last word box ends 57 OCR units
    (0.4 of a text height) before the right column's first begins, which is
    narrower than a word space. A candidate is a vertical rule spanning
    COLUMN_SPAN of the band that no word crosses by more than COLUMN_CROSS
    (see there), and words fall on the side their CENTRE does, as
    nameplate.words_in() has them fall inside a box.

    ⚠️ **A rule within BORDER_MAX_W of the box's own edges is the border, not
    a column boundary.** Ayer's Sarsaparilla (Augusta Chronicle, 27 January
    1899) is a single column inside a ruled border whose right rule sits 9 px
    in, and splitting there moved two words of the border's own OCR noise to
    the end of the ad.

    ⚠️ **Lines are gathered by the vertical CENTRE of each word against the
    last one's, not by nameplate.rows_of().** That groups by each word's TOP
    against the FIRST word of the row, which is right across a page-wide band
    and wrong inside a narrow column: a word with no ascender sits lower, and
    "our" in the Tanner ad's right column fell 101 units below its own line's
    first word against a 70-unit tolerance, landing at the end of the line.
    The chain against the previous word absorbs that drift (19 units) while
    the line spacing it must not cross is 460.

    ⚠️ **Each column ends with a period, his call of 25 September 2026**
    ("Go with A"), because the reading ran "…to a fish hook Furniture One of
    our stores…" across the Tanner ad's column break. The period is OUR mark,
    not the page's (the OCR carries almost none), as transcribe.join_items()'s
    is; it goes at every column and band break but not after the last, and
    never after a column that already ends in punctuation.

    Returns the text; a box with no interior rule and no column rule still
    reads through this, since the line gathering is the better one."""
    per = pi.page.scale * pi.scale                   # small px per OCR unit
    med = (nameplate.page_median_height(coords["words"]) or 1) * per
    words = [(w[0] * per, w[1] * per, w[2] * per, w[3] * per, w[4])
             for w in coords["words"]]
    if is_rule is None:
        is_rule = pi.rule_finder(med, words)
    x0, y0 = int(box[0] * per), int(box[1] * per)
    x1, y1 = int((box[0] + box[2]) * per), int((box[1] + box[3]) * per)
    xa, xb = x0 + 6, x1 - 6
    if xb - xa < 8 or y1 - y0 < 2:
        return ocr_text(nameplate.words_in(coords["words"], box))

    # the box's own rules, as runs of rows, merged across a hairline gap
    runs, y = [], y0
    while y < y1:
        if is_rule(y, xa, xb):
            j = y
            while j + 1 < y1 and is_rule(j + 1, xa, xb):
                j += 1
            if runs and y - runs[-1][1] <= 3:
                runs[-1] = (runs[-1][0], j)
            else:
                runs.append((y, j))
            y = j + 1
        else:
            y += 1
    bands, y = [], y0
    for a, b in runs:
        if a - y > COLUMN_MIN_ROWS * med:
            bands.append((y, a))
        y = b + 1
    if y1 - y > COLUMN_MIN_ROWS * med:
        bands.append((y, y1))

    edge = max(6, int(pi.w * rules.BORDER_MAX_W))
    slop = max(2.0, COLUMN_CROSS * med)
    out = []
    for top, bot in bands:
        band = [w for w in words if top <= w[1] + w[3] / 2.0 < bot
                and x0 <= w[0] + w[2] / 2.0 < x1]
        if not band:
            continue
        ttop = min(w[1] for w in band)
        tbot = max(w[1] + w[3] for w in band)
        cuts = []
        for vx, vt, vb in pi.vrules(rules.BOX_MIN_VRULE, skip_dark=False):
            if not (x0 + edge < vx < x1 - edge):
                continue
            if min(vb, tbot) - max(vt, ttop) < COLUMN_SPAN * (tbot - ttop):
                continue
            if any(min(vx - w[0], w[0] + w[2] - vx) > slop for w in band
                   if w[0] < vx < w[0] + w[2]):
                continue
            cuts.append(vx)
        left = x0
        for right in sorted(cuts) + [x1]:
            col = [w for w in band if left <= w[0] + w[2] / 2.0 < right]
            left = right
            lines = []
            for w in sorted(col, key=lambda w: w[1] + w[3] / 2.0):
                centre = w[1] + w[3] / 2.0
                last = lines[-1][-1] if lines else None
                if last is not None and centre - (last[1] + last[3] / 2.0) <= COLUMN_LINE * med:
                    lines[-1].append(w)
                else:
                    lines.append([w])
            piece = " ".join(" ".join(
                w[4] for line in lines for w in sorted(line, key=lambda w: w[0])).split())
            if piece:
                out.append(piece)
    ended = [p if p[-1] in COLUMN_END_MARKS else p + "." for p in out[:-1]]
    return " ".join(ended + out[-1:])


def clip_ad(lccn, date, ed=1, seq=1, phrase=None, log=print):
    """With a phrase (from AD_PHRASES, via search): the printed BORDER
    around it if the advertisement is boxed (ad_box), else the block of
    set text around it (block_around), which is where legible advertising
    lives. Without one: the largest rule-closed display item on the front
    page whose OCR sells something, which on most pages the OCR cannot
    read well enough to say.

    ⚠️ The border comes first and no size cap applies to it, his rule of
    22 September 2026 on the Tanner Mercantile advertisement (Douglas
    Enterprise, 13 July 1907): "err on the side of looser rather than
    tighter crops that fall precisely along column gutters". That ad is
    a box across the whole page and 40 percent of its height; block_around
    shipped one column of it, cut at MAX_BLOCK_FRAC, because MAX_BLOCK_W
    and MAX_BLOCK_FRAC exist to bound a walk that found no boundary, and
    a border IS the boundary. See rules.PageInk.border_box for how one is
    read. The block path keeps its caps and now takes the same margin a
    headline gets (LOOSE_W, LOOSE_H), so a crop that does stop on a
    gutter shows the gutter rather than cutting the B of "Best" off.
    ⚠️ The alt text and the advertising-word check read the words inside
    the TIGHT box, never the margin: the margin is the neighbour's."""
    meta = _meta(lccn, date)
    pages = ghn_api.issue_pages(lccn, date, ed)
    if seq < 1 or seq > len(pages):
        raise npc.Refused(f"no seq-{seq} in this issue")
    page = pages[seq - 1]
    c = page.coords()
    area = float(c["width"] * c["height"])
    if phrase:
        hit = find_phrase(c["words"], phrase)
        if not hit:
            raise npc.Refused(f"phrase {phrase!r} not found on the page's OCR")
        pi = rules.PageInk(page)
        box = ad_box(pi, c, hit)
        boxed = box is not None
        if boxed:
            crop = _loosen(box, c, BOX_MARGIN_W, BOX_MARGIN_H)
        else:
            box = block_around(pi, c, hit, allow_display=True, log=log,
                               split_wide_headings=True)
            if not box:
                raise npc.Refused("the advertisement could not be closed on the grid")
            crop = _loosen(box, c, LOOSE_W, LOOSE_H)
        inside = nameplate.words_in(c["words"], box)
        # ⚠️ A boxed advertisement is one item but not one column, so its
        # words are read band by band and column by column (column_text);
        # ocr_text's page-wide rows interleave them. The words are the same
        # words, so ad_markers, legibility and the vocabulary gate are not
        # affected -- only the order they are read in.
        text = column_text(pi, c, box) if boxed else ocr_text(inside)
        if len(ad_markers(text)) < 2:
            raise npc.Refused("the block around the phrase does not read as an advertisement")
    else:
        boxed = False
        best = None
        for s, raw, seg in items.snapped("ad", page, c):
            inside = nameplate.words_in(c["words"], s)
            text = ocr_text(inside)
            if len(ad_markers(text)) < AD_MARKERS:
                continue
            if s[2] * s[3] < MIN_AD_FRAC * area:
                continue
            if best is None or s[2] * s[3] > best[0][2] * best[0][3]:
                best = (s, inside, text)
        if best is None:
            raise npc.Refused("no rule-closed advertisement with advertising words")
        box, inside, text = best
        crop = box
    verdict, page_hits = _verdict("ad", lccn, date, inside, c["words"], True)
    image_box, data = _fetch(page, crop)
    leg, n = legibility(inside)
    if leg >= LEGIBLE:
        words, generated = text, False
    else:
        words = transcribe.transcribe(data, date[:4], log=log)
        if not words:
            raise npc.Refused(f"advertisement OCR illegible ({leg:.0%}) and not transcribed")
        generated = True
        hits = vocabulary_hits(words)
        if hits:
            verdict = _review(verdict, f"the transcribed advertisement carries {sorted(hits)}")
    return _result("ad", page, meta, date, ed, box, image_box, data, verdict,
                   page_hits, _curl(words), generated, {"phrase": phrase, "boxed": boxed})


def _rows(words):
    return [sorted(rw, key=lambda w: w[0])
            for rw in nameplate.rows_of(sorted(words, key=lambda w: (w[1], w[0])), row_tol=0.5)]


def row_has_rule(pi, sx0, sx1, ya, yb):
    """Is there a printed horizontal rule between OCR rows at `ya` and `yb`,
    over columns [sx0, sx1) of `pi`?

    ⚠️ A margin either side of the gap: OCR word boxes are taller than the
    glyphs, so a rule sits INSIDE the box rows as often as between them,
    and a search-driven ad crop chained three advertisements through two
    clearly printed rules before the margin was added.

    ⚠️ Isolation, not a bare darkness threshold, is what makes a row the
    rule. See RULE_PAPER_MAX above: on a dense page a single row of tight
    body-text leading measures just as dark as a printed rule over the
    padded window, and a bare `any(d >= HRULE_MIN_DARK)` cannot tell them
    apart -- it missed a real rule at 0.430 and caught a false one at
    0.475 on the same page, in opposite directions, from one threshold.
    A rule is a thin, ISOLATED spike with paper close on both sides; tight
    body text is a multi-row cluster of glyph ink with no such isolation,
    even where its darkest single row clears the threshold.

    ⚠️ Isolation is checked on the RUN of consecutive candidate-dark rows,
    not row by row: see RULE_MAX_RUN above. A rule two rows wide has each
    of its rows sitting right next to the other, so testing each row's
    own ±RULE_ISOLATION neighbours in isolation makes the two rows shadow
    each other and the rule vanishes. The run's OUTSIDE edges are what
    isolation actually means; RULE_MAX_RUN is what stops that same test
    reading a whole multi-row glyph cluster as one wide rule."""
    pad = 4 + RULE_ISOLATION
    a, b = max(0, pi.y_small(ya) - pad), pi.y_small(yb) + pad
    if b <= a:
        return False
    dark = pi.row_dark(sx0, sx1, a, b)
    n = len(dark)
    i = 0
    while i < n:
        if dark[i] < RULE_CANDIDATE_MIN_DARK:
            i += 1
            continue
        j = i
        while j < n and dark[j] >= RULE_CANDIDATE_MIN_DARK:
            j += 1
        if j - i <= RULE_MAX_RUN:
            before = dark[max(0, i - RULE_ISOLATION):i]
            after = dark[j:j + RULE_ISOLATION]
            if (not before or max(before) <= RULE_PAPER_MAX) and \
               (not after or max(after) <= RULE_PAPER_MAX):
                return True
        i = j
    return False


MIN_SPLIT_FRAC = 0.30    # ⚠️ Added 15 September 2026, measuring the AD lane's
                         # own candidates before turning this on there: a
                         # boxed display ad's own decorative border rule
                         # sits a few px inside its column's edge, and
                         # without a width floor wide_heading_split() reads
                         # it as a banner divider and returns a ~10px sliver
                         # of the ad rather than declining. Measured on 5
                         # real hits (all "sarsaparilla" on the same title,
                         # a boxed patent-medicine ad), the false candidate's
                         # own half ran 3.0-6.1% of cb's width; the two real
                         # banner splits measured here (the Augusta Herald's
                         # "COTTON MARKET" and a "sewing machines" ad on the
                         # Union Recorder of 27 February 1906) both ran
                         # 49-51%. 0.30 sits with a wide margin either side
                         # of both real numbers seen so far.


def wide_heading_split(pi, cb, y0_small, y1_small):
    """If `cb` (small-image x0,x1) is a BANNER spanning two real, narrower
    print columns -- straddled by a genuine interior vertical rule that
    continues well past the heading's own bottom (`y1_small`) -- return
    the LEFT half of `cb` to follow instead. None if there is no such
    rule, it is not roughly centred (MIN_SPLIT_FRAC on both sides), or
    there is more than one candidate (ambiguous; leave `cb` alone).

    "COTTON MARKET" on the Augusta Herald of 19 February 1918 is set as a
    banner across two narrower columns whose CONTENT below it is two
    unrelated streams: a cotton-price table on the left, an unrelated
    advertisement then a different cotton report on the right.
    nameplate.rows_of groups both sides' words into one "row" wherever
    their y happens to line up, which reads as neither -- "AUGUSTACOTTON
    COTTONSEED FOR" was one such row, the OCR of two unrelated columns'
    words merged as if they were one line. `column_bounds` correctly
    returns the banner's own OUTER bounds (it does not stop at an interior
    rule the SEED itself crosses, by design -- a multi-column advertisement
    or headline keeps going to the next gutter), so nothing upstream of
    here ever sees the split.

    LEFT, not a choice keyed to the search hit: ordinary reading order for
    a multi-column layout under one banner is to read the first (leftmost)
    column top to bottom before the next, exactly as `find_phrase`'s own
    reading order already assumes elsewhere."""
    candidates = [(x, t, b) for x, t, b in pi.vrules()
                  if cb[0] + 4 < x < cb[1] - 4 and b > y1_small + rules.MIN_SPAN * pi.h]
    if len(candidates) != 1:
        return None
    vx = candidates[0][0]
    width = cb[1] - cb[0]
    if width <= 0 or min(vx - cb[0], cb[1] - vx) < MIN_SPLIT_FRAC * width:
        return None
    return (cb[0], vx)


def block_around(pi, coords, seed, allow_display, log=print, max_frac=None,
                 rule_test=row_has_rule, split_wide_headings=False, diagnostics=None):
    """The column block of set text around `seed` words: x from the page's
    gutters (rules.py), rows from the OCR, walking up and down from the
    seed's row while rows are close together and no printed rule lies
    between them. `allow_display` keeps display-size rows (an ad's own
    heading); without it a display row ends the block (the next item's
    heading ends a market table). Returns an OCR box or None.

    ⚠️ Rows, not pixels, for the vertical extent. The pixel gap walk found
    nothing to close on 17 of 40 market pages: body type is set with gaps
    smaller than any page-relative gap and the walk ran to its cap. Rows
    know where lines are; the pixels are asked only whether a rule sits
    between two of them.

    `split_wide_headings`: narrow a banner heading to its left column
    before building rows at all -- see wide_heading_split(). Market lane
    since 13 September 2026; the ad lane's own phrase hits sit inside a
    wide banner-style heading too (large display ads spanning most of the
    page), and 15 September 2026 measured a real instance -- a "sewing
    machines" ad merged with an unrelated LOCAL MENTION column of grocery
    notices via exactly this shape -- so it is wired in there as well.

    `diagnostics`: an optional dict this function fills IN PLACE (never
    read) with {"top": info_or_None, "bottom": info_or_None} recording
    exactly why each direction's walk stopped -- see closure_margins(),
    which is the only real caller. Filled at the moment of the SAME break
    or return this function already takes, so it can never drift out of
    sync with the box actually returned the way a caller reconstructing
    the reason from the finished box alone would risk doing (found the
    hard way, 15 September 2026: on a dense market table, the finished
    box's own +1-med padding routinely overlapped the very next EXCLUDED
    row, so a reconstruction keyed on the box's y-range picked the wrong
    row as "included" and reported a phantom near-miss with a zero
    gap). No cost when omitted (`is not None` guards every write)."""
    cw, ch = coords["width"], coords["height"]
    words = coords["words"]
    med = nameplate.page_median_height(words) or 1
    x0 = min(w[0] for w in seed); x1 = max(w[0] + w[2] for w in seed)
    y0 = min(w[1] for w in seed); y1 = max(w[1] + w[3] for w in seed)
    cb = pi.column_bounds(pi.from_ocr((x0, y0, x1 - x0, y1 - y0)), mode="column")
    if cb is None or (cb[1] - cb[0]) > MAX_BLOCK_W * pi.w:
        return None
    if split_wide_headings:
        split = wide_heading_split(pi, cb, pi.y_small(y0), pi.y_small(y1))
        if split is not None:
            cb = split
    per = pi.page.scale * pi.scale                    # small px per OCR unit
    cx0, cx1 = int(cb[0] / per), int(cb[1] / per)
    incol = [w for w in words if cx0 <= w[0] + w[2] / 2.0 < cx1]
    rows = _rows(incol)
    if not rows:
        return None
    # the row holding the seed
    sy = (y0 + y1) / 2.0
    idx = min(range(len(rows)), key=lambda i: abs(min(w[1] for w in rows[i]) + max(w[3] for w in rows[i]) / 2.0 - sy))
    cap = (max_frac or MAX_BLOCK_FRAC) * ch
    sx0, sx1 = cb

    def rule_between(ya, yb):
        return rule_test(pi, sx0, sx1, ya, yb)

    def row_top(i):
        return min(w[1] for w in rows[i])

    def row_bot(i):
        return max(w[1] + w[3] for w in rows[i])

    def row_h(i):
        return max(w[3] for w in rows[i])

    def is_display(i):
        return row_h(i) >= 1.6 * med

    def _note(direction, j, reason, ratio):
        if diagnostics is not None:
            diagnostics[direction] = {"reason": reason, "text": ocr_text(rows[j]), "ratio": ratio}

    lo = hi = idx
    while lo > 0:
        j = lo - 1
        gap = row_top(lo) - row_bot(j)
        # ⚠️ An ad's own heading is admitted whatever the gap below it, not
        # just up to the ordinary 2.2*med body-line ceiling: the whitespace
        # a printer sets between a display headline and the body under it
        # routinely dwarfs body-line leading, and this docstring already
        # promises a display row is kept when allow_display. "Important to
        # the Public" on the Daily Constitutionalist of 1 October 1872 (the
        # Cooke's clothing ad, 14 September 2026, his flagged crop) sits 652
        # units -- 6.9x the page median -- above "FOR CLOTHING AND HATS",
        # and the plain gap test cut the heading off before allow_display
        # ever got a say. rule_between() and the block-height cap below are
        # still the backstops: a real printed rule, or the block simply
        # growing too tall, still stops the climb.
        display_head = allow_display and is_display(j)
        if gap > 2.2 * med and not display_head:
            _note("top", j, "gap", (gap - 2.2 * med) / (2.2 * med))
            break
        if rule_between(row_bot(j), row_top(lo)):
            _note("top", j, "rule", None)
            break
        if is_display(j) and not allow_display:
            _note("top", j, "display-boundary", None)
            break
        # ⚠️ The down-walk's own paragraph-break guard, mirrored upward,
        # but WITHOUT its "j - idx > 3" grace period. Without a guard at
        # all, a market section whose own heading reads no taller than
        # its body (an older, cruder typeset -- "Sandersville Prices
        # Current" measured 1.37x the page median on the Savannah Morning
        # News of 18 April 1873, under the 1.6x is_display floor) has NO
        # backstop at all in this direction: neither a rule nor a display
        # row ever fires, and the climb ran straight through an unrelated
        # advertisement and two OTHER towns' price lists above it, all the
        # way to the top of the column. ⚠️ The grace period itself is
        # wrong to mirror: down-walk needs it because the row right below
        # a heading (its own byline or subhead) often carries extra lead
        # from the heading, not because a section starts more than three
        # rows from its hit -- but when the hit itself IS the heading
        # (the common case here), the gap directly ABOVE it is exactly
        # the previous section's own boundary, and a grace period is what
        # let the climb sail straight past it (126 units against a
        # 105-unit PARA_GAP threshold, dropped because it fell on the
        # very first row considered) before finally stopping four
        # sections later.
        if not allow_display and gap > PARA_GAP * med:
            _note("top", j, "paragraph-gap", (gap - PARA_GAP * med) / (PARA_GAP * med))
            break
        if not allow_display and idx - j > MARKET_ROWS:
            _note("top", j, "row-count-cap", None)
            break
        if row_bot(hi) - row_top(j) > cap:
            # ⚠️ The top is the cap, not a rule or a gap: the block begins
            # mid-item ("ment is seven days the longest", Savannah Morning
            # News, 13 January 1871). Nothing to show. Diagnostics are moot:
            # there is no box for a caller to have asked about this one.
            return None
        lo = j
        if is_display(j) and allow_display:
            continue
    else:
        if diagnostics is not None:
            diagnostics["top"] = None       # reached the column's own top; nothing outside
    paragraphs = 0
    while hi < len(rows) - 1:
        j = hi + 1
        gap = row_top(j) - row_bot(hi)
        # ⚠️ Mirrors the up-walk's own display_head allowance (15 September
        # 2026): an ad's own CLOSING signature is set in display type with
        # oversized leading above it, exactly as its opening heading is
        # below it. Found by crop_closure_check.py's first live run, on a
        # Castoria ad (sn89053972, 15 September 1919) whose crop ended
        # "...Philadelphia Bulletin Children Cry For" -- cut off one row
        # short of the stylized "CASTORIA" wordmark that line is the
        # caption for. Same backstops as the up-walk: rule_between() and
        # the height cap below still stop the walk.
        display_tail = allow_display and is_display(j)
        if gap > 2.2 * med and not display_tail:
            _note("bottom", j, "gap", (gap - 2.2 * med) / (2.2 * med))
            break
        if rule_between(row_bot(hi), row_top(j)):
            _note("bottom", j, "rule", None)
            break
        if is_display(j) and not allow_display and j > idx:
            _note("bottom", j, "display-boundary", None)
            break
        # ⚠️ A market report is its heading and the paragraph under it. The
        # Marietta Journal of 21 November 1878 ran "Marietta Market Report"
        # as the first item of its local notes, and the walk carried on
        # through the court week and a robbery. A paragraph break (a gap
        # over PARA_GAP of the body type) after at least three rows below
        # the seed ends the block when `allow_display` is off.
        if not allow_display and gap > PARA_GAP * med and j - idx > 3:
            _note("bottom", j, "paragraph-gap", (gap - PARA_GAP * med) / (PARA_GAP * med))
            break
        if not allow_display and j - idx > MARKET_ROWS:
            _note("bottom", j, "row-count-cap", None)
            break
        if row_bot(j) - row_top(lo) > cap:
            _note("bottom", j, "cap", None)
            break
        hi = j
    else:
        if diagnostics is not None:
            diagnostics["bottom"] = None    # reached the column's own bottom; nothing outside
    top, bot = row_top(lo), row_bot(hi)
    # ⚠️ A block is at least MIN_BLOCK_ROWS rows and MIN_BLOCK_FRAC of the
    # page: "MOTT'S LIVER PILLS cure torpidity" came back as a two-line
    # sliver 0.7% of the page deep, a reading notice cut from its column.
    if hi - lo + 1 < MIN_BLOCK_ROWS or (bot - top) < MIN_BLOCK_FRAC * ch:
        return None
    pad = int(1.0 * med)                 # 0.6 cut the top line of a Savannah
                                         # produce column through its figures
    return (cx0, max(0, top - pad), cx1 - cx0, min(ch, bot + pad) - max(0, top - pad))


def closure_margins(pi, coords, seed, allow_display, log=print, max_frac=None,
                    rule_test=row_has_rule, split_wide_headings=False):
    """ADVISORY ONLY, never a gate: runs `block_around` ITSELF, with its
    `diagnostics` instrumentation on, and returns just the diagnostics --
    why did the walk stop on each side? Built 15 September 2026 for a
    periodic audit, after a crop that closed cleanly by every existing
    check (rights, vocabulary, ad_markers, legibility) still shipped
    truncated -- the walk's own stopping decision was never itself a
    thing anyone asked about. Takes the SAME arguments as block_around
    (not a pre-built box) and calls it directly, which is what makes the
    answer trustworthy: the reason reported is the box's ACTUAL reason,
    not a reconstruction that can drift out of sync with it.

    ⚠️ A reconstruction WAS tried first, keyed off the finished box's own
    y-range, and it was wrong on real data: on a dense market table the
    box's own +1-med padding routinely overlapped the very next EXCLUDED
    row, so the reconstruction picked the wrong row as "included" and
    reported a phantom near-miss with a zero gap on posts that were
    actually fine. Reusing block_around's own walk instead of guessing
    at its result from the outside closes that off by construction.

    Possible reasons, both lanes now (extended to market 15 September
    2026, once this instrumented approach made it safe to):

      "rule"              a printed rule -- confident, structural
      "gap"               the ordinary 2.2*med gap ceiling; `ratio` is
                          how far past it the actual gap fell -- near 0
                          is a near miss, large is confident
      "display-boundary"  `not allow_display` only: a display row is
                          NEVER admitted there by design (the next
                          item's own heading ends a market table) --
                          confident, not a miss of any kind
      "paragraph-gap"     `not allow_display` only: PARA_GAP's own
                          narrower ceiling (with the down-walk's 3-row
                          grace period); `ratio` against PARA_GAP*med
                          the same way "gap"'s is
      "row-count-cap"     `not allow_display` only: MARKET_ROWS --
                          confident, an 80-row backstop essentially
                          never meant to be the real reason
      "cap"               the block already as tall as `max_frac` of
                          the page allows -- confident, structural

    `None` on a side means the walk reached the column's own edge with
    nothing outside it. The whole result is `None` (not a dict) if
    `block_around` itself refused the crop -- there is no box for a
    caller to have asked about. A person reading a flagged case decides;
    this only narrows down what to look at."""
    diagnostics = {}
    box = block_around(pi, coords, seed, allow_display, log=log, max_frac=max_frac,
                       rule_test=rule_test, split_wide_headings=split_wide_headings,
                       diagnostics=diagnostics)
    if box is None:
        return None
    return diagnostics


def find_phrase(words, phrase):
    """The word boxes of the first occurrence of `phrase` in reading order."""
    toks = tokens(phrase)
    seq = reading_order(words)
    normed = [norm(w[4]).strip() for w in seq]
    # ⚠️ Prefix, not equality: the search stems, so "market report" is
    # answered with pages saying "market reports" and "Local Markets".
    for i in range(len(seq) - len(toks) + 1):
        if all(normed[i + k].startswith(toks[k]) for k in range(len(toks))):
            return seq[i:i + len(toks)]
    return None


def clip_market(lccn, date, ed=1, seq=1, phrase="cotton market", log=print):
    meta = _meta(lccn, date)
    pages = ghn_api.issue_pages(lccn, date, ed)
    if seq < 1 or seq > len(pages):
        raise npc.Refused(f"no seq-{seq} in this issue")
    page = pages[seq - 1]
    c = page.coords()
    hit = find_phrase(c["words"], phrase)
    if not hit:
        raise npc.Refused(f"phrase {phrase!r} not found on the page's OCR")
    pi = rules.PageInk(page)
    box = block_around(pi, c, hit, allow_display=False, log=log, max_frac=MARKET_MAX_FRAC,
                       split_wide_headings=True)
    if not box:
        raise npc.Refused("the market item could not be closed on the grid")
    inside = nameplate.words_in(c["words"], box)
    leg, n = legibility(inside)
    if leg < LEGIBLE:
        raise npc.Refused(f"market OCR illegible ({leg:.0%} of {n} tokens)")
    # ⚠️ The phrase is shape, not genre: "cotton market" sits in prose about
    # a farmer's crop as readily as over a price list. A market report is a
    # TABLE, and a table is figures: a fifth of its tokens at least.
    tab = tabular(inside)
    if tab < TABULAR:
        raise npc.Refused(f"not a table: {tab:.0%} of tokens are figures")
    verdict, page_hits = _verdict("market", lccn, date, inside, c["words"], True)
    image_box, data = _fetch(page, box)
    words = cut_band(ocr_text(inside), MARKET_ALT_CHARS)
    return _result("market", page, meta, date, ed, box, image_box, data, verdict,
                   page_hits, _curl(words), False, {"phrase": phrase})


def local_column(pi, coords, seed):
    """(x0, x1) in OCR units: the column the seed words sit in, read from
    the pixels of a band of the page around them at the image's own
    resolution, never from the page's gutters. Walking outward from the
    seed's centre along the band's column-darkness profile, the first run
    of LOCAL_GUTTER columns averaging under LOCAL_CLEAR is a gutter, and
    the column ends at its near side. None if either walk reaches the
    band's edge, which is a column that could not be read, not one the
    width of the band.

    ⚠️ Exists because a want-ad department is set at its own measure
    inside a border, so its internal column rule is on no page-level
    gutter: on the Brunswick News of 14 July 1927 the grid's column began
    in the neighbouring column's tail and cut the last word off every line.
    ⚠️ At the image's resolution, not PageInk's 1400px page, and not from
    the OCR either. Measured on that page: the gutter between the LOST
    and FOR SALE columns is about 20 image pixels with a dotted rule down
    its middle, which is 5 pixels at 1400 and reads as grain, and the OCR
    boxes of the two columns come within 5-8 units of each other, the
    same as its inter-word gaps. The band costs one fetch a candidate.
    ⚠️ It reads NARROW on the left of a hanging-indented column, since only
    first lines ink the indent. classified_block() therefore widens the
    word test by an em on that side and takes the box's edges from the
    words of the rows it keeps; this only says which words are in the
    column."""
    from PIL import Image
    import io
    page = pi.page
    x0 = min(w[0] for w in seed); x1 = max(w[0] + w[2] for w in seed)
    y0 = min(w[1] for w in seed); y1 = max(w[1] + w[3] for w in seed)
    ix, iy, iw, ih = page.to_image((x0, y0, x1 - x0, y1 - y0))
    cx, cy = ix + iw // 2, iy + ih // 2
    reach, half = int(page.image_w * LOCAL_REACH), int(page.image_h * LOCAL_SPAN)
    bx0, bx1 = max(0, cx - reach), min(page.image_w, cx + reach)
    by0, by1 = max(0, cy - half), min(page.image_h, cy + half)
    data = page.fetch_crop((bx0, by0, bx1 - bx0, by1 - by0), width=bx1 - bx0)
    im = Image.open(io.BytesIO(data)).convert("L")
    ink = im.point(lambda v: 255 if v < pi.thresh else 0)
    n, h = ink.size
    # ⚠️ Binarized ink share per column, in LOCAL_SLICES horizontal slices.
    # Ink share and not gray means: on the faint Brunswick scan the gutter's
    # paper is dirtier (gray 205) than the mean of a text column (206), and
    # on the dense Georgian the band's brightest column means are text, so
    # a gray "paper" level is wrong on both; dirty paper binarizes to no
    # ink at all. Slices, because a banner crossing the band spoils one
    # slice's profile and the scans are skewed (the Georgian's rule moves
    # 8px a slice), so boundaries are found per slice and matched across
    # them with `drift`.
    step_h = max(1, h // LOCAL_SLICES)
    slices = []
    for k in range(LOCAL_SLICES):
        part = ink.crop((0, k * step_h, n, min(h, (k + 1) * step_h)))
        slices.append([v / 255.0 for v in part.resize((n, 1), Image.BOX).get_flattened_data()])
    start = cx - bx0
    need = max(4, int(page.image_w * LOCAL_GUTTER))
    wide = max(2 * need, int(page.image_w * LOCAL_WIDE))
    pad = max(2, int(page.image_w * 0.001))
    drift = max(need, int(page.image_w * LOCAL_DRIFT))

    def boundaries(s):
        """Boundary x's in one slice. ⚠️ Two structures count, and a bare
        clear run of `need` does not: a WIDE clear run, or an inked column
        with `need` of clear on BOTH sides (a column rule, dotted or solid,
        in its gutter). The Brunswick column carries a typographic river,
        a wobbly white channel 4-8px wide through "occupies", "Close in."
        and "rooms for", present in three slices of four, and a run test
        read it as the gutter. A river is never 13px wide and never has a
        rule down its middle."""
        out = set()
        clear = [v <= LOCAL_CLEAR for v in s]
        run = 0
        for x in range(n):
            if clear[x]:
                run += 1
                continue
            if run >= wide:
                out.add(x - run); out.add(x - 1)             # the run's two ends,
                out.add(x - run // 2)                        # and its middle, which is
            run = 0                                          # where another slice's
        if run >= wide:                                      # rule mark lands
            out.add(n - run); out.add(n - run // 2)
        x = 0
        while x < n:
            if s[x] < LOCAL_RULE:
                x += 1
                continue
            # the rule's own body: a scanned rule is 3-8px wide with gray
            # shoulders (the Georgian's peaks 0.99 over two columns and
            # ramps 0.11-0.8 for three either side), so the body is every
            # inked column touching the peak, and the clear flanks begin
            # beyond it
            a = x
            while a > 0 and not clear[a - 1]:
                a -= 1
            b = x
            while b + 1 < n and not clear[b + 1]:
                b += 1
            if (b - a + 1) <= wide and a - need >= 0 and b + need < n \
                    and all(clear[a - need:a]) and all(clear[b + 1:b + need + 1]):
                out.add((a + b) // 2)
            x = b + 1
        return sorted(out)

    marks = [boundaries(s) for s in slices]
    ks = min(LOCAL_SLICES - 1, max(0, (cy - by0) // step_h))    # the seed's own slice

    def agreed(x, k0):
        """The slices besides `k0` with a boundary within `drift` of x."""
        return sum(1 for k, m in enumerate(marks) if k != k0 and any(abs(x - y) <= drift for y in m))

    def walk(step):
        """The seed slice's own nearest boundary that one other slice
        corroborates. ⚠️ Only when the seed slice has no boundary at all
        on this side does any other slice's, corroborated by a third,
        stand in: a seed near the top of the page puts the running head in
        its own slice (the Georgian of 1 October 1908, whose seed slice
        held no structure while the two below it held both rules). Not
        "any two slices" outright: the white around the WANTS lettering
        above the Brunswick LOST column gave two slices a wide run whose
        ends agreed, in the middle of the seed slice's own words."""
        own = sorted((x for x in marks[ks] if (x - start) * step >= iw // 2),
                     key=lambda x: abs(x - start))
        for x in own:
            if agreed(x, ks) >= 1:
                return x - step * pad
        if own:
            return None
        rest = sorted({x for k, m in enumerate(marks) if k != ks
                       for x in m if (x - start) * step >= iw // 2},
                      key=lambda x: abs(x - start))
        for x in rest:
            if agreed(x, None) >= LOCAL_AGREE:
                return x - step * pad
        return None

    left, right = walk(-1), walk(1)
    if left is None or right is None or right - left < need:
        return None
    s = page.scale                                     # image px per OCR unit
    return (int((bx0 + max(0, left)) / s), int((bx0 + min(n, right + 1)) / s))


def classified_lead_rows(rows, loose=False):
    """The rows that open a classified item the 20th-century way: one to
    three lead words from CLASSIFIED_LEADS, a dash, and a capital or
    figure. "FOR SALE—Nice fat fryers" and "ROOM—Large cool room" count;
    "WASHINGTON—The Senate" does not, since a city is not a lead. ⚠️ The
    dash is optional when the lead is set in capitals: the OCR dropped it
    from "FOR RENT — Three unfurnished" on the Brunswick page. With
    `loose`, CLASSIFIED_LOOSE_RE counts as well."""
    out = []
    for r in rows:
        text = ROW_NOISE_RE.sub("", ocr_text(r))
        m = CLASSIFIED_LEAD_RE.match(text)
        if m:
            lead = [t for t in re.split(r"[\s.']+", m.group(1).lower()) if t]
            if lead and all(t in CLASSIFIED_LEADS for t in lead) and (m.group(2) or m.group(1).isupper()):
                out.append(r)
                continue
        if loose and CLASSIFIED_LOOSE_RE.match(text):
            out.append(r)
    return out


def classified_heading(row):
    """Whether a row is a classified item's own heading, the 19th-century
    way: "Lost", "TO RENT", "Horse Stolen", "Wanted to Rent" set over a
    paragraph whose first word is in small capitals and carries no dash
    (the Augusta Chronicle of 8 March 1874, the Savannah Morning News of
    7 November 1868). Up to CLASSIFIED_HEAD_WORDS tokens, at least one of
    them a list word and none of them anything else -- a token that BEGINS
    with a list word passes, since the OCR read "TO rentT" for TO RENT."""
    toks = [re.sub(r"[^a-z]", "", w[4].lower()) for w in row]
    toks = [t for t in toks if t]
    if not toks or len(toks) > CLASSIFIED_HEAD_WORDS:
        return False
    hits = 0
    for t in toks:
        if t in CLASSIFIED_LEADS:
            hits += 1
        elif not any(t.startswith(l) and len(l) >= 4 for l in CLASSIFIED_LEADS):
            return False
    return hits >= 1


def heading_text(row):
    """A heading's words as the list words the test matched: "TO rentT" is
    "TO RENT". The OCR reads display capitals worst, and the alt is read
    aloud; a token the list did not match is kept as read."""
    out = []
    for w in row:
        t = re.sub(r"[^a-z]", "", w[4].lower())
        if not t:
            continue
        if t not in CLASSIFIED_LEADS:
            t = next((l for l in sorted(CLASSIFIED_LEADS, key=len, reverse=True)
                      if t.startswith(l) and len(l) >= 4), t)
        out.append(t.upper())
    return " ".join(out)


def _to_paper(pi, sx0, sx1, y_ocr, step, med, reach=2.5):
    """From OCR row `y_ocr`, out (up if step < 0) through inked small-image
    rows to the first paper row, no further than `reach` body heights; the
    OCR edge itself if paper is nearer than a line's height, or never
    comes. Returns OCR units."""
    per = pi.page.scale * pi.scale
    y = int(y_ocr * per)
    limit = int(reach * med * per)
    line = max(1, int(0.5 * med * per))
    if not (0 <= y < pi.h) or sx1 <= sx0:
        return y_ocr
    stop = y + step * limit
    lo, hi = (min(y, stop), max(y, stop))
    lo, hi = max(0, lo), min(pi.h, hi)
    dark = pi.row_dark(sx0, sx1, lo, hi)
    seq = list(range(y, stop, step))
    inked = 0
    for k, yy in enumerate(seq):
        if not (lo <= yy < hi):
            break
        if dark[yy - lo] <= PAPER_ROW:
            if inked >= line:
                return int(yy / per)
            return y_ocr
        inked += 1
    return y_ocr


def classified_block(pi, coords, seed, log=print, column=None, rule_test=row_has_rule):
    """(box, items, rows, head) for the run of classified items around
    `seed`, or None; `head` is the category subhead row when one heads the
    block. The column is local_column()'s; its rows are cut into ITEMS at
    printed rules and paragraph gaps, and a one-row heading is joined to
    the paragraph under it; the seed's item must LEAD -- open with LEAD—
    (classified_lead_rows) or carry a heading of its own
    (classified_heading) -- or this is not a classified; then whole
    neighbouring items are added below and above while each leads, until
    a display row, a category subhead over a LEAD— item (which is kept,
    and heads the block), a gap wide enough to hold an unread subhead,
    or the caps. The box's x comes from the kept rows' own words, padded,
    never from the pixel column: see local_column()'s hanging-indent note.
    `column` and `rule_test` are for the tests, which have no page. A
    heading the OCR could not read ("rm KLM" for FOR RENT) stays in the
    crop and out of the words, since the alt is what a reader hears."""
    words = coords["words"]
    med = nameplate.page_median_height(words) or 1
    if column is None:
        column = local_column(pi, coords, seed)
    if column is None:
        return None
    cx0, cx1 = column[0] - med, column[1]        # an em of slack on the left:
    incol = [w for w in words if cx0 <= w[0] + w[2] / 2.0 < cx1]   # hanging indents
    rows = _rows(incol)
    if not rows:
        return None
    per = pi.page.scale * pi.scale                # small px per OCR unit, for the rule test
    sx0, sx1 = int(column[0] * per), int(column[1] * per)
    top = lambda i: min(w[1] for w in rows[i])
    bot = lambda i: max(w[1] + w[3] for w in rows[i])
    def high(i):
        # ⚠️ The second-tallest word, not the tallest, on a row of three or
        # more: the 19th-century notice opens with its first word in small
        # capitals ("ONE LARGE STORE", the Augusta Chronicle of 8 March
        # 1874, an initial twice the body height), and the tallest word
        # alone called every such item display type and refused it.
        hs = sorted((w[3] for w in rows[i]), reverse=True)
        return hs[1] if len(hs) >= 2 else hs[0]     # (the smaller of two: "lanta 4510"
                                                    # carried one tall digit box)
    text_left = min(w[0] for r in rows for w in r)   # the column's own text edge

    def caps_heading(i):
        # a row of one to four words set in capitals, no dash: "LAUNDRY
        # MISPLACED Lost" (Macon 1924), "MASONIC NOTICE" (Savannah 1868),
        # "STORAGE" (Augusta 1874). It heads the paragraph under it; whether
        # the item then LEADS is judged in leads()
        toks = [w[4].strip(".,;:") for w in rows[i]]
        caps = [t for t in toks if t.isupper() and len(t) >= 2]
        return 1 <= len(toks) <= CLASSIFIED_HEAD_WORDS and len(caps) >= max(1, len(toks) - 1) \
            and sum(len(t) for t in caps) >= 4 and not CLASSIFIED_LOOSE_RE.match(ocr_text(rows[i])) \
            and high(i) < 1.6 * med \
            and min(w[0] for w in rows[i]) <= text_left + 3 * med
        # ...not display type (a running head or banner), and flush left: a
        # notice signs off in capitals set to the right ("THOS. HARRISON,
        # Columbus, Ga.", Savannah 1868), and that is a signature, not the
        # heading of what follows

    def heading(i):
        return (classified_heading(rows[i]) or caps_heading(i)) and not classified_lead_rows([rows[i]])

    # rows -> segments: a rule, a paragraph gap, or a heading row starts a
    # new one. ⚠️ A heading starts one whatever the gap above it: on the
    # Augusta page "TO RENT" sits 0.5 body heights under the previous
    # notice's dateline and 1.3 above its own paragraph, so by gaps alone
    # it belonged to the wrong item.
    segs = [[0]]
    for i in range(1, len(rows)):
        gap = top(i) - bot(i - 1)
        # ⚠️ The rule test only where the rows do not overlap: a drop
        # capital or a descender makes the boxes of two consecutive rows
        # overlap, and an inverted range handed to row_has_rule() split
        # the Savannah "Lost" notice of 1868 in two mid-sentence.
        toks = [w[4].strip(".,;:") for w in rows[i]]
        if len(toks) <= 2 and all(len(t) <= 3 for t in toks) and \
                (len(toks) == 1 or any(ch.isdigit() for t in toks for ch in t)):
            segs[-1].append(i)                    # "14", "tf", "07 1t": the item's own key.
            continue                              # Not "rm KLM": that is an unread subhead
        rule = gap > 0 and rule_test(pi, sx0, sx1, bot(i - 1), top(i))
        # ...and so does a row set larger than the one above it: the next
        # notice's own heading ("STORAGE", 1.58 body heights, not on the
        # list) sat 0.9 under "Apply at this office" and rode into the item.
        taller = high(i) >= CLASSIFIED_DISPLAY * med > high(i - 1)
        if heading(i) or taller or gap > CLASSIFIED_PARA_GAP * med or rule:
            segs.append([i])
        else:
            segs[-1].append(i)
    # segments -> items: a heading row heads the paragraph under it, in
    # its own segment or the next
    items = []
    for s in segs:
        if items and items[-1]["head"] is not None and not items[-1]["rows"] and not heading(s[0]):
            items[-1]["rows"] = s
            continue
        if heading(s[0]):
            items.append({"head": s[0], "rows": s[1:]})
        else:
            items.append({"head": None, "rows": s})
    items = [it for it in items if it["rows"]]        # a heading over a heading is dropped
    if not items:
        return None
    first = lambda it: it["rows"][0] if it["head"] is None else it["head"]
    last = lambda it: it["rows"][-1]
    sy = (min(w[1] for w in seed) + max(w[1] + w[3] for w in seed)) / 2.0
    si = min(range(len(items)),
             key=lambda k: min(abs(top(first(items[k])) - sy), abs(bot(last(items[k])) - sy)))
    if not (top(first(items[si])) - med <= sy <= bot(last(items[si])) + med):
        return None

    def dash_led(it, loose=False):
        return bool(classified_lead_rows([rows[it["rows"][0]]], loose=loose))

    def leads(it, loose=False):
        # ⚠️ A heading counts only at display size: the want-ad heads
        # measured run 2.0-2.3 body heights (Augusta 1874, Savannah 1868,
        # sn85034215 1873), while a column of local notes sets bold
        # body-size heads ("Situation Wanted.", "Dog Collars.", "Mayor's
        # Hours", the Savannah Republican of 21 May 1867) and read as items.
        if it["head"] is not None:
            h = rows[it["head"]]
            if classified_heading(h) and high(it["head"]) >= CLASSIFIED_DISPLAY * med:
                return True
            # a capitals heading leads when a list word is in it ("LAUNDRY
            # MISPLACED Lost"); "MASONIC NOTICE" and "ANNOUNCEMENT" do not
            toks = [re.sub(r"[^a-z]", "", w[4].lower()) for w in h]
            if any(t in CLASSIFIED_LEADS and t not in ("for", "to", "or", "and") for t in toks):
                return True
        return dash_led(it, loose)

    def catchline(it):
        # a reader advertisement opens with a word or two in capitals and
        # runs on: "HAVE your pictures framed", "COME IN and look", "I HAVE
        # the largest" (the Macon Telegraph of 1 December 1895). A local
        # note does not ("To Kill the Curculio.", "Dog Collars.")
        r = rows[it["rows"][0]]
        text = ocr_text(r)
        if re.match(r"^[A-Z][A-Za-z ,.']{0,24}[—–-]", text):
            return False                          # a dateline: "WASHINGTON, Dec. 1.—"
        toks = [w[4] for w in r]
        for n in (1, 2):                          # the capitals, then a lower-case word on the row
            caps = " ".join(toks[:n]).strip(".,;:")
            if len(toks) > n and len(caps.replace(" ", "")) >= 3 and caps.isupper() \
                    and toks[n][:1].islower():
                return True
        return False                              # "MASONIC NOTICE" alone on its row is a heading

    def indented(it):
        # a paragraph that continues an item opens indented; the block's
        # own left edge is where its leads begin
        r = rows[it["rows"][0]]
        return min(w[0] for w in r) >= left_edge + 0.8 * med

    def is_display(it):
        # any row at display size, or the FIRST row merely taller: "STORAGE"
        # over the next merchant's notice measured 1.58 body heights, a hair
        # under the 1.6 the rest of this module calls display, and rode in
        return (any(high(i) >= 1.6 * med for i in it["rows"])
                or high(it["rows"][0]) >= CLASSIFIED_DISPLAY * med)

    def is_centred_head(it):
        # a one-row item, short and centred in the column, is a subhead the
        # OCR could not read ("rm KLM" for FOR RENT on the Brunswick page):
        # kept in the crop when it heads the block, never walked through
        if it["head"] is not None or len(it["rows"]) != 1:
            return False
        r = rows[it["rows"][0]]
        rx0 = min(w[0] for w in r); rx1 = max(w[0] + w[2] for w in r)
        width = cx1 - cx0
        return (rx1 - rx0) <= 0.6 * width and abs((rx0 + rx1) / 2.0 - (cx0 + cx1) / 2.0) <= 0.12 * width

    def is_subhead(it):
        # a heading over a LEAD— item is the CATEGORY's subhead, not the item's own
        return it["head"] is not None and dash_led(it, loose=True)

    if not leads(items[si]) or is_display(items[si]):
        return None
    left_edge = min(w[0] for i in items[si]["rows"] for w in rows[i])
    lo = hi = si
    count = 1
    cap = CLASSIFIED_MAX_FRAC * coords["height"]
    height = lambda a, b: bot(last(items[b])) - top(first(items[a]))
    grow = {"down": True, "up": not is_subhead(items[si])}
    while grow["down"] or grow["up"]:
        for side in ("down", "up"):
            if not grow[side]:
                continue
            k = hi + 1 if side == "down" else lo - 1
            if k < 0 or k >= len(items) or count >= CLASSIFIED_MAX_ITEMS:
                grow[side] = False
                continue
            gap = (top(first(items[k])) - bot(last(items[hi])) if side == "down"
                   else top(first(items[lo])) - bot(last(items[k])))
            a, b = (lo, k) if side == "down" else (k, hi)
            if gap > CLASSIFIED_UNREAD_GAP * med or height(a, b) > cap:
                grow[side] = False
                continue
            if is_display(items[k]) or (side == "down" and is_centred_head(items[k])):
                grow[side] = False
                continue
            if side == "up" and is_centred_head(items[k]):
                lo = k                            # an unread subhead heads the block
                grow[side] = False
                continue
            if not leads(items[k], loose=True):
                if items[k]["head"] is not None:
                    grow[side] = False            # headed, so its own thing: "ANNOUNCEMENT"
                    continue                      # over the Cadillac agent's paragraph
                # A plain paragraph with no lead is one of two things, told
                # apart by its first line. Opening with a catchline in
                # capitals and no dash it is a sibling reader ad ("HAVE your
                # pictures framed cheap", Macon 1895) and joins as an item.
                # INDENTED, it is the neighbouring item's second paragraph
                # (the Savannah "Horse Stolen" notice of 1868 sets its
                # reward line a paragraph apart, 1.2 body heights in, and
                # the crop ended mid-notice without this): going down it
                # continues the item just taken; going up it belongs to the
                # leading item above it, which is taken with it. Anything
                # else -- a bold body-size head over a local note, a flush
                # paragraph of someone else's matter, a dateline -- ends the
                # walk. ⚠️ Not "a rule between them": the printed rules of
                # the Macon column were not all found, and a rule that IS
                # found says only that two things are separate, which a
                # paragraph gap says as well.
                if catchline(items[k]) and not is_centred_head(items[k]):
                    if side == "down":
                        hi = k
                    else:
                        lo = k
                    count += 1
                    continue
                if indented(items[k]):
                    if side == "down":
                        hi = k
                        continue
                    if k - 1 >= 0 and leads(items[k - 1], loose=True) and not is_display(items[k - 1]) \
                            and height(k - 1, hi) <= cap and count < CLASSIFIED_MAX_ITEMS:
                        lo = k - 1
                        count += 1
                        if is_subhead(items[lo]):
                            grow[side] = False
                        continue
                grow[side] = False
                continue
            if side == "down":
                if is_subhead(items[k]):          # the next category begins: stop short
                    grow[side] = False
                    continue
                hi = k
            else:
                lo = k
                if is_subhead(items[k]):          # this category's subhead: keep it, stop
                    grow[side] = False
            count += 1
    head = rows[items[lo]["head"]] if is_subhead(items[lo]) else None
    kept_items = items[lo:hi + 1]
    body = [w for it in kept_items if not is_centred_head(it) for i in it["rows"] for w in rows[i]]
    body += [w for it in kept_items if it["head"] is not None and rows[it["head"]] is not head
             for w in rows[it["head"]]]
    pad = int(0.6 * med)
    # ⚠️ x padded no further than the pixel column: on the Georgian the
    # gutter is 12px, under an em of padding, and the crop took a sliver
    # of the neighbouring column's letters
    x0 = max(0, min(w[0] for w in body) - pad, column[0])
    x1 = min(coords["width"], max(w[0] + w[2] for w in body) + pad, column[1])
    y0 = top(first(items[lo])); y1 = bot(last(items[hi]))
    # ⚠️ Each edge walked out to paper on the pixels, a little way: the
    # OCR read nothing of "lanta 4510.", the last line of the Georgian's
    # fourth item, and the crop cut that line in half. A row of type the
    # OCR missed is still ink; the walk stops at the first paper row, or
    # gives up and keeps the OCR edge if none comes within reach.
    y0 = _to_paper(pi, sx0, sx1, y0, -1, med)
    y1 = _to_paper(pi, sx0, sx1, y1, +1, med)
    y0 = max(0, y0 - pad); y1 = min(coords["height"], y1 + pad)
    box = (x0, y0, x1 - x0, y1 - y0)
    out_rows = []
    for it in kept_items:
        if is_centred_head(it):
            continue                              # unread; nothing to say aloud
        if it["head"] is not None and rows[it["head"]] is not head:
            h = rows[it["head"]]                  # an item's own heading, as its list words
            out_rows.append([(h[0][0], h[0][1], h[0][2], h[0][3], heading_text(h) + ".")])
        out_rows += [rows[i] for i in it["rows"]]
    return box, count, out_rows, head


def clip_classified(lccn, date, ed=1, seq=1, phrase=None, log=print):
    """A run of classified items -- LOST, FOR SALE, FOR RENT and what is
    under them -- found by search on an item phrase and closed by
    classified_block(). OCR only, like the market lane: the items on the
    page that prompted this read at 79-92 percent."""
    phrase = phrase or CLASSIFIED_PHRASES[0]
    meta = _meta(lccn, date)
    pages = ghn_api.issue_pages(lccn, date, ed)
    if seq < 1 or seq > len(pages):
        raise npc.Refused(f"no seq-{seq} in this issue")
    page = pages[seq - 1]
    c = page.coords()
    hit = find_phrase(c["words"], phrase)
    if not hit:
        raise npc.Refused(f"phrase {phrase!r} not found on the page's OCR")
    pi = rules.PageInk(page)
    got = classified_block(pi, c, hit, log=log)
    # ⚠️ The phrase is shape, not genre, as everywhere here: "furnished
    # rooms" sits in a hotel's display advertisement and "liberal reward"
    # in a story about a lost child. classified_block() refuses unless the
    # item holding the phrase opens LEAD—, from CLASSIFIED_LEADS.
    if got is None:
        raise npc.Refused("the phrase is not inside a classified item")
    box, n_items, rows, head = got
    inside = [w for r in rows for w in r]
    leg, n = legibility(inside)
    if leg < LEGIBLE:
        raise npc.Refused(f"classified OCR illegible ({leg:.0%} of {n} tokens)")
    text = ocr_text(inside)
    if head is not None:
        text = heading_text(head) + ". " + text
        inside = list(head) + inside
    verdict, page_hits = _verdict("classified", lccn, date, inside, c["words"], True)
    low = " " + re.sub(r"\s+", " ", text.lower()) + " "
    flagged = sorted(w for w in CLASSIFIED_REVIEW if f" {w}" in low or f" {w}," in low)
    if CLASSIFIED_REVIEW_RE.search(low):
        flagged.append(CLASSIFIED_REVIEW_RE.search(low).group(0))
    if flagged:
        verdict = _review(verdict, f"the block reads like a wanted notice: {flagged}")
    image_box, data = _fetch(page, box)
    words = cut_band(text, MARKET_ALT_CHARS)
    return _result("classified", page, meta, date, ed, box, image_box, data, verdict,
                   page_hits, _curl(words), False,
                   {"phrase": phrase, "items": n_items})


def clip(lane, lccn, date, ed=1, seq=1, phrase=None, log=print):
    if lane == "nameplate":
        return clip_nameplate(lccn, date, ed, log=log)
    if lane == "headline":
        return clip_headline(lccn, date, ed, seq if seq and seq > 1 else None, log=log)
    if lane == "article":
        return clip_article(lccn, date, ed, seq if seq and seq > 1 else None, log=log)
    if lane == "ad":
        return clip_ad(lccn, date, ed, seq, phrase, log=log)
    if lane == "market":
        return clip_market(lccn, date, ed, seq, phrase or MARKET_PHRASES[0], log=log)
    if lane == "classified":
        return clip_classified(lccn, date, ed, seq, phrase, log=log)
    if lane == "cartoon":
        import pictures                      # imports this module; resolved late
        return pictures.clip_cartoon(lccn, date, ed, seq if seq and seq > 1 else None, log=log)
    raise ValueError(f"unknown lane {lane!r}")


def market_candidates(rights, **kw):
    return search_candidates(MARKET_PHRASES, rights, **kw)


def ad_candidates(rights, **kw):
    return search_candidates(AD_PHRASES, rights, **kw)


def classified_candidates(rights, **kw):
    # ⚠️ per_phrase high enough to walk EVERY decade: search_candidates()
    # stops a phrase once it has per_phrase hits, and at 50 a decade the ad
    # lane's 200 reaches 1906 and never the 1910s, where the want-ad
    # department lives (20,342 pages say "light housekeeping" in that
    # decade against 1,582 in the 1890s). Seven decades, 50 each, is 350.
    kw.setdefault("per_phrase", 400)
    return search_candidates(CLASSIFIED_PHRASES, rights, **kw)


def cartoon_candidates(rights, **kw):
    kw.setdefault("date_lo", CARTOON_SEARCH_FROM)
    return search_candidates(CARTOON_PHRASES, rights, **kw)


def search_candidates(phrases, rights, date_lo="1867-01-01", date_hi="1930-12-31",
                      per_phrase=200, log=print):
    """(lccn, date, ed, seq, phrase) for search hits on postable issues.
    Cached searches, a few pages per phrase, the date window split by decade
    so no single window returns the whole corpus (README's date trap)."""
    out, seen = [], set()
    lo, hi = int(date_lo[:4]), int(date_hi[:4])
    for phrase in phrases:
        got = 0
        for y0 in range(lo, hi + 1, 10):
            y1 = min(hi, y0 + 9)
            d1 = f"{y0:04d}-01-01" if y0 > lo else date_lo
            d2 = f"{y1:04d}-12-31" if y1 < hi else date_hi
            try:
                hits = ghn_api.search(phrase, d1, d2, rows=50)
            except ghn_api.FetchError as e:
                log(f"  search {phrase!r} {y0}s: {e}")
                continue
            for it in hits:
                lccn = it.get("lccn"); d = it.get("date") or ""
                if len(d) != 8 or lccn not in rights or rights[lccn].get("postable") != "yes":
                    continue
                if not ghn_api.LCCN_RE.match(lccn):
                    continue            # The Red and Black is "gua1179162": the
                                        # client refuses it, so it is not a candidate
                date = f"{d[:4]}-{d[4:6]}-{d[6:]}"
                key = (lccn, date, int(it.get("sequence") or 1))
                if key in seen:
                    continue
                seen.add(key)
                out.append((lccn, date, 1, key[2], phrase))
                got += 1
            if got >= per_phrase:
                break
    return out
