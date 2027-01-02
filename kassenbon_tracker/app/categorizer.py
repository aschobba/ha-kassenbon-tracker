"""German grocery product categorization and product-group normalization engine."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class CategoryDef:
    name: str
    color: str
    icon: str


DEFAULT_CATEGORIES: list[CategoryDef] = [
    CategoryDef("Obst & Gemüse", "#22c55e", "🥦"),
    CategoryDef("Milchprodukte & Eier", "#38bdf8", "🥛"),
    CategoryDef("Fleisch & Wurst", "#ef4444", "🥩"),
    CategoryDef("Fisch & Meeresfrüchte", "#06b6d4", "🐟"),
    CategoryDef("Backwaren & Brot", "#f59e0b", "🥖"),
    CategoryDef("Grundnahrungsmittel & Konserven", "#eab308", "🍝"),
    CategoryDef("Tiefkühl & Fertiggerichte", "#6366f1", "🧊"),
    CategoryDef("Süßwaren & Snacks", "#ec4899", "🍫"),
    CategoryDef("Getränke Alkoholfrei", "#0ea5e9", "🥤"),
    CategoryDef("Alkohol", "#a855f7", "🍷"),
    CategoryDef("Kaffee & Tee", "#92400e", "☕"),
    CategoryDef("Drogerie & Hygiene", "#14b8a6", "🧴"),
    CategoryDef("Haushalt & Reinigung", "#64748b", "🧽"),
    CategoryDef("Haushaltswaren & Geschirr", "#0d9488", "🍽️"),
    CategoryDef("Pflanzen & Blumen", "#4ade80", "🌷"),
    CategoryDef("Freizeit, Spielzeug & Schreibwaren", "#8b5cf6", "🧸"),
    CategoryDef("Tierbedarf", "#84cc16", "🐾"),
    CategoryDef("Pfand & Leergut", "#10b981", "♻️"),
    CategoryDef("Rabatte & Coupons", "#f97316", "🏷️"),
    CategoryDef("Sonstiges", "#94a3b8", "📦"),
]

CATEGORY_COLORS: dict[str, str] = {c.name: c.color for c in DEFAULT_CATEGORIES}
CATEGORY_ICONS: dict[str, str] = {c.name: c.icon for c in DEFAULT_CATEGORIES}


@dataclass
class CustomRule:
    id: int
    pattern: str
    match_type: str  # contains | regex | exact
    category: str
    product_group: str
    priority: int = 100


# Unambiguous brands, abbreviations and misleading names ("Russisch Brot" is a biscuit). They also win over the AI, which guesses wrongly here
# ("ALOUETTE KÜTU" = Küchentücher was filed as cheese). U/Ü/V variants are common OCR misreads.
STRONG_RULES: list[tuple[str, str, str]] = [
    (r"\bk[üu]t[üu]\b|\bk[üu]chent[üu]ch\w*|\bhaushaltsroll\w*|\btopa\b|\balo[uv]ette\b", "Hygiene & Papierwaren", "Drogerie & Hygiene"),
    (r"\bmeridol\b|\bzahn(?:pflege|creme|pasta|b[üu]rsten?|seide)\b", "Zahnpflege", "Drogerie & Hygiene"),
    (r"\bfacelle\b|\bsch[wuv]anger\w*", "Hygieneartikel", "Drogerie & Hygiene"),
    (r"\bdomol\b|\bdenkmit\b|\bpril\b|\bsomat\b", "Haushalt & Reinigung", "Haushalt & Reinigung"),
    (
        r"\b(?:trink|wein|wei(?:ß|ss)wein|rotwein|sekt|bier|cocktail)gl(?:as|[äa]e?ser)\b|\bservierplatte\b"
        r"|\b\w*besteck\b|\bair\s?up\s+flasche\b",
        "Geschirr & Küchenbedarf",
        "Haushaltswaren & Geschirr",
    ),
    (
        r"\bforsythi\w*|\bweidenk(?:ä|ae)tz\w*|\bweihn(?:achts)?\.?\s?stern\b|\bchrysan\w*|\bnelkensch(?:ö|oe)n\b"
        r"|\b(?:blumen|rosen|tulpen)?strau(?:ß|ss)\b|\btulpen?\b|\borchidee\w*|\btopfpflanze\w*|\bschnittblumen\b",
        "Pflanzen & Blumen",
        "Pflanzen & Blumen",
    ),
    (
        r"\bzeitschrif\w*|\bpresseerzeugnis\w*|\bzeitung\b|\bpatronen\s+bla\w*|\btintenpatrone\w*|\balleskleber\b",
        "Zeitschriften & Schreibwaren",
        "Freizeit, Spielzeug & Schreibwaren",
    ),
    (
        r"\bfifa\b|\bpanini\w*|\bsticker\w*|\bfigures\b|\bplaymobil\b|\blego\b|\bknallbonbon\w*",
        "Spielzeug & Sammelartikel",
        "Freizeit, Spielzeug & Schreibwaren",
    ),
    # Ehrmann Grand Dessert: "GR. DESSERT VAN", "GD CHOCOLATE"
    (
        r"\bgr(?:and)?\b\.?\s*dessert\b|\bgd\s+(?:cho|scho|van|doub|dou|stra|erdb|car|kar|nuss|nut|caf|haz|has)\w*",
        "Milchdessert",
        "Milchprodukte & Eier",
    ),
    (
        r"\bzimtos\b|\bcini[\s-]*minis\b|\bcorn\s?flakes\b|\bfrosties\b|\bsmacks\b|\bchoco\s*krispies\b",
        "Müsli & Cerealien",
        "Grundnahrungsmittel & Konserven",
    ),
    (r"\brussisch(?:es)?\s*brot\b", "Süßigkeiten & Kekse", "Süßwaren & Snacks"),
]

# Built-in German supermarket rules: (keyword_regex, product_group, category)
# Ordered from most specific to more general.
BUILTIN_RULES: list[tuple[str, str, str]] = [
    # Pfand & Leergut
    (r"\b(pfand|leergut|einwegpfand|mehrwegpfand|dpg[- ]?pfand|kastenpfand)\b", "Pfand & Leergut", "Pfand & Leergut"),
    # Rabatte & Coupons
    (r"\b(rabatt|coupon|lidl\s*plus|payback|sofortrabatt|preisnachlass|aktion|treue|gutschein|nachlass|reduziert)\b", "Rabatt / Coupon", "Rabatte & Coupons"),

    # Abbreviated names that would match a wrong rule further down or none at all
    (r"\b\w*br(?:ö|oe)tch\w*", "Brötchen & Gebäck", "Backwaren & Brot"),
    (r"\bcurry\s+h(?:ä|ae)h\w*", "Tiefkühl & Fertiggerichte", "Tiefkühl & Fertiggerichte"),
    (r"\w*sauc\w*|\w*so(?:ß|ss)e\b|\bchili\s*(?:oil|öl)\b|\brotkrautsalat\b", "Soßen, Aufstriche & Konserven", "Grundnahrungsmittel & Konserven"),
    (r"\bbackkakao\b|\bmuskat\w*|\bschwarzk(?:ü|ue)mm\w*|\bbourb\w*\.?\s*van\w*|\btortenguss\b|\ble(?:be)?nsmittelf\w*|\bdekor\s+knallbunt\b|\bmandeln\s+gehob\w*|\bbr(?:ü|ue)he\b", "Backzutaten & Gewürze", "Grundnahrungsmittel & Konserven"),
    (r"\bchia\b", "Müsli & Cerealien", "Grundnahrungsmittel & Konserven"),
    (r"\bexpr\.?\s*basm\w*", "Reis & Hülsenfrüchte", "Grundnahrungsmittel & Konserven"),
    (r"\bmulti-?\s?vit\w*", "Saft & Smoothie", "Getränke Alkoholfrei"),
    (r"^cc\s+(?:z\.|ew\b|_|zero|light)|\bair\s?up\s+pod\w*", "Softdrinks & Schorle", "Getränke Alkoholfrei"),
    (r"\bgraf\s+v\.?\s*wackerb\w*", "Wein & Sekt", "Alkohol"),
    (r"\bpumpkin\s+spice\b", "Kaffee", "Kaffee & Tee"),
    (r"\bgm\s+hellwach\b", "Tee", "Kaffee & Tee"),
    (r"^extra\s+(?:prof|fr)\.", "Süßigkeiten & Kekse", "Süßwaren & Snacks"),
    (r"\bweihnachtsman\w*|\bosterhase\w*", "Schokolade", "Süßwaren & Snacks"),
    (r"\berdn(?:ü|ue)sse\b", "Chips & Nüsse", "Süßwaren & Snacks"),
    (r"\bcremissimo\b", "Tiefkühl & Fertiggerichte", "Tiefkühl & Fertiggerichte"),
    (r"\bwindbeutel\b", "Kuchen & Süßgebäck", "Backwaren & Brot"),
    (r"\btortill\w*(?!.*chips)", "Brot & Toast", "Backwaren & Brot"),
    (r"\bwhey\b", "Proteinprodukte", "Milchprodukte & Eier"),
    (r"\bfassbut\w*", "Butter & Margarine", "Milchprodukte & Eier"),
    (r"\bsahnej\w*", "Joghurt & Quark", "Milchprodukte & Eier"),
    (r"\bgrie(?:ß|ss)p\w*", "Milchdessert", "Milchprodukte & Eier"),
    (r"\b\w*kr(?:ä|ae)uter$", "Gemüse", "Obst & Gemüse"),
    (r"\ball\s+in\s+one\b.*tab|\ballzweckt(?:ü|ue)cher\b|\btasche\s+rewe\b", "Haushalt & Reinigung", "Haushalt & Reinigung"),

    # Obst & Gemüse
    (r"\bbanan\w*", "Bananen", "Obst & Gemüse"),
    (r"\b(apfel|äpfel|aepfel|elstar|braeburn|pink\s*lady|jonagold|gala)\b", "Äpfel", "Obst & Gemüse"),
    (r"\b(birne|birnen)\b", "Birnen", "Obst & Gemüse"),
    (r"\b(erdbeer\w*|himbeer\w*|heidelbeer\w*|blaubeer\w*|brombeer\w*|beeren)\b", "Beeren", "Obst & Gemüse"),
    (r"\b(traube\w*|weintraube\w*)\b", "Trauben", "Obst & Gemüse"),
    (r"\b(orange\w*|mandarin\w*|clementin\w*|zitrone\w*|limette\w*|grapefruit)\b", "Zitrusfrüchte", "Obst & Gemüse"),
    (r"\b(avocado\w*)\b", "Avocado", "Obst & Gemüse"),
    (r"\b(mango|ananas|kiwi|melone|wassermelone|pfirsich|nektarine|pflaume|kirsche\w*)\b", "Obst (Sonstiges)", "Obst & Gemüse"),
    (r"\b(tomate\w*|rispentom\w*|cherrytom\w*|cocktailtom\w*|romatom\w*)\b", "Tomaten", "Obst & Gemüse"),
    (r"\b(gurke\w*|salatgurk\w*|minigurk\w*)\b", "Gurken", "Obst & Gemüse"),
    (r"\b(paprika\w*|spitzpaprika)\b", "Paprika", "Obst & Gemüse"),
    (r"\b(kartoffel\w*|drillinge|süßkartoffel\w*|suesskartoffel\w*)\b", "Kartoffeln", "Obst & Gemüse"),
    (r"\b(zwiebel\w*|schalotte\w*|knoblauch|lauch|porree|frühlingszw\w*)\b", "Zwiebeln & Knoblauch", "Obst & Gemüse"),
    (r"\b(möhre\w*|moehre\w*|karotte\w*|bundmöhre\w*)\b", "Karotten", "Obst & Gemüse"),
    (r"\b(salat|rucola|feldsalat|eisbergsalat|romana|spinat|babyspinat)\b", "Salat & Spinat", "Obst & Gemüse"),
    (r"\b(brokkoli|blumenkohl|zucchini|aubergine|champignon\w*|pilze|spargel|kohlrabi|sellerie|radieschen|fenchel|kürbis|kuerbis|weißkohl|rotkohl|wirsing|ingwer|kräuter|basilikum|petersilie|schnittlauch)\b", "Gemüse", "Obst & Gemüse"),

    # Milchprodukte & Eier
    (r"\b(haferdrink|hafermilch|sojadrink|sojamilch|mandeldrink|mandelmilch|barista\s*hafer|oatly)\b", "Pflanzendrink", "Milchprodukte & Eier"),
    (r"\b(vollmilch|h-milch|frischmilch|weidemilch|fettarme\s*milch|milch\s*1,5|milch\s*3,5|milch)\b", "Milch", "Milchprodukte & Eier"),
    (r"\b(butter|kerrygold|süßrahm|suessrahm|margarine|rama|becel|sanella|streichzart)\b", "Butter & Margarine", "Milchprodukte & Eier"),
    (r"\b(gouda|emmentaler|edamer|cheddar|mozzarella|parmesan|grana|feta|hirtenkäse|camembert|brie|bergkäse|frischkäse|philadelphia|exquisa|buko|ricotta|mascarpone|käse|kaese|scheibenkäse|reibekäse)\b", "Käse", "Milchprodukte & Eier"),
    (r"\b(joghurt|jogurt|skyr|quark|speisequark|magerquark|kefir|buttermilch|ayran|actimel|danone|alpro)\b", "Joghurt & Quark", "Milchprodukte & Eier"),
    (r"\b(sahne|schlagsahne|koch sahne|creme\s*fraiche|crème\s*fraîche|schmand|saure\s*sahne)\b", "Sahne & Schmand", "Milchprodukte & Eier"),
    (r"\b(eier|freilandeier|bodenhaltung|bio-eier|10\s*eier|6\s*eier)\b", "Eier", "Milchprodukte & Eier"),
    (r"\b(pudding|milchreis|grießbrei|mousse|monte|dessert)\b", "Milchdessert", "Milchprodukte & Eier"),

    # Fleisch & Wurst
    (r"\b(hähnchen\w*|haehnchen\w*|hühner\w*|pute\w*|puten\w*|geflügel\w*)\b", "Geflügel", "Fleisch & Wurst"),
    (r"\b(hackfleisch|rinderhack|gemischtes\s*hack|schweinehack|tatar|bolognese)\b", "Hackfleisch", "Fleisch & Wurst"),
    (r"\b(rind\w*|steak|entrecote|filet|gulasch|schnitzel|schwein\w*|kotelett|nacken|bauchspeck|bacon|geschnetzeltes)\b", "Frischfleisch", "Fleisch & Wurst"),
    (r"\b(salami|schinken|mortadella|lyoner|leberwurst|mettwurst|bratwurst|bockwurst|wiener|frankfurter|currywurst|fleischwurst|aufschnitt|wurst|würstchen|cabano\w*|bifi|fleischsalat)\b", "Wurst & Aufschnitt", "Fleisch & Wurst"),
    (r"\b(tofu|veggie|vegan\w*\s*(schnitzel|wurst|hack|burger|filet)|plant[- ]?based)\b", "Fleischalternative", "Fleisch & Wurst"),

    # Fisch & Meeresfrüchte
    (r"\b(lachs|räucherlachs|forelle|thunfisch|hering|matjes|makrele|kabeljau|seelachs|dorade|garnele\w*|shrimps|fischstäbchen|fischfilet|fisch)\b", "Fisch & Meeresfrüchte", "Fisch & Meeresfrüchte"),

    # Backwaren & Brot
    (r"\b(brötchen|broetchen|semmel|laugenstange|laugenbrezel|brezel|croissant|baguette|ciabatta)\b", "Brötchen & Gebäck", "Backwaren & Brot"),
    (r"\b(\w*toast\w*|sandwich|\w*brot\b|\w*br[oöø]d\b|zwieback|wraptortilla|wraps|pita)\b", "Brot & Toast", "Backwaren & Brot"),
    (r"\b(kuchen|muffin|donut|berliner|krapfen|teilchen|plunder|torte|hefezopf|stollen)\b", "Kuchen & Süßgebäck", "Backwaren & Brot"),

    # Kaffee & Tee
    (r"\b(kaffee|espresso|cappuccino|latte|bohnen|filterkaffee|kaffeepads|kapseln|nespresso|jacobs|lavazza|tchibo|melitta|dallmayr|senseo)\b", "Kaffee", "Kaffee & Tee"),
    (r"\b(tee|kräutertee|früchtetee|grüntee|schwarztee|kamille|pfefferminz|teekanne|messmer)\b", "Tee", "Kaffee & Tee"),

    # Alkohol
    (r"\b(bier|pils|weizen|helles|kölsch|altbier|radler|ipa|krombacher|warsteiner|bitburger|becks|paulaner(?!\s*spezi)|erdinger|augustiner|jever|radeberger|veltin\w*|oettinger)\b", "Bier", "Alkohol"),
    (r"\b(wein|rotwein|weißwein|weisswein|rosé|rosewein|riesling|chardonnay|merlot|primitivo|grauburgunder|sekt|prosecco|champagner|aperol|hugo)\b", "Wein & Sekt", "Alkohol"),
    (r"\b(gin|wodka|vodka|rum|whisky|whiskey|likör|likoer|schnaps|korn|jägermeister|ramazzotti|baileys|tequila)\b", "Spirituosen", "Alkohol"),

    # Getränke Alkoholfrei
    (r"\b(mineralwasser|wasser|sprudel|still|medium|gerolsteiner|apollinaris|volvic|vittel|adelholzener|selters|saskia)\b", "Wasser", "Getränke Alkoholfrei"),
    (r"\b(cola|pepsi|fanta|sprite|mezzo|spezi|paulaner\s*spezi|limonade|limo|eistee|fuze|lipton|red\s*bull|energy|monster|bionade|schweppes|schorle|mate)\b", "Softdrinks & Schorle", "Getränke Alkoholfrei"),
    (r"\b(saft|orangensaft|apfelsaft|multivitamin|nektar|smoothie|hohes\s*c|granini|innocent)\b", "Saft & Smoothie", "Getränke Alkoholfrei"),

    # Süßwaren & Snacks
    (r"\b(schokolade|milka|ritter\s*sport|lindt|kinder|duplo|hanuta|ferrero|nutella|toblerone|snickers|mars|twix|bounty|kitkat|praline\w*|nougat)\b", "Schokolade", "Süßwaren & Snacks"),
    (r"\b(chips|flips|nachos|tortilla\s*chips|salzstangen|brezel\s*snacks|cracker|erdnüsse|nüsse|cashew|pistazien|studentenfutter|pringles|funny[- ]?frisch|lorenz)\b", "Chips & Nüsse", "Süßwaren & Snacks"),
    (r"\b(haribo|gummibär\w*|fruchtgummi|lakritz|bonbon|kaugummi|keks\w*|leibniz|oreo|prinzenrolle|waffel\w*|riegel|müsliriegel)\b", "Süßigkeiten & Kekse", "Süßwaren & Snacks"),

    # Tiefkühl & Fertiggerichte
    (r"\b(pizza|tiefkühl|tk-|pommes|kroketten|lasagne|frosta|iglo|dr\.?\s*oetker|wagner|speiseeis|eiscreme|magnum|ben\s*&\s*jerry|häagen|langnese|pfannengericht|fertiggericht)\b", "Tiefkühl & Fertiggerichte", "Tiefkühl & Fertiggerichte"),

    # Grundnahrungsmittel & Konserven
    (r"\b(nudeln|pasta|spaghetti|penne|fusilli|macaroni|tagliatelle|gnocchi|spätzle|barilla|de\s*cecco)\b", "Pasta & Nudeln", "Grundnahrungsmittel & Konserven"),
    (r"\b(reis|basmati|jasminreis|risotto|couscous|bulgur|quinoa|linsen\w*|kichererbsen|bohnen)\b", "Reis & Hülsenfrüchte", "Grundnahrungsmittel & Konserven"),
    (r"\b(mehl|zucker|puderzucker|vanillezucker|backpulver|hefe|salz|pfeffer|gewürz|zimt|paprikapulver|curry|brühe|gemüsebrühe)\b", "Backzutaten & Gewürze", "Grundnahrungsmittel & Konserven"),
    (r"\b(olivenöl|rapsöl|sonnenblumenöl|speiseöl|essig|balsamico|öl\b|oel\b)\b", "Öl & Essig", "Grundnahrungsmittel & Konserven"),
    (r"\b(müsli|muesli|haferfloc\w*|cornflakes|cerealien|granola|porridge|kellogg)\b", "Müsli & Cerealien", "Grundnahrungsmittel & Konserven"),
    (r"\b(marmelade|konfitüre|honig|aufstrich|erdnussbutter|hummus|pesto|tomatenmark|passata|passierte|gehackte\s*tomaten|ketchup|senf|mayonnaise|mayo|sojasauce|sauce|soße|dressing|suppe|eintopf|konserve|mais|erbsen|oliven)\b", "Soßen, Aufstriche & Konserven", "Grundnahrungsmittel & Konserven"),

    # Drogerie & Hygiene
    (r"\b(shampoo|duschgel|duschbad|\w*seife|deo|deodorant|zahnpasta|zahnbürste|mundspülung|zahnseide|\w*creme|\w*lotion|lippenpflege|rasierer|rasierklinge|rasierschaum|parfüm|nivea|dove|balea|jolea|isana|elmex|oral-b|colgate)\b", "Körperpflege", "Drogerie & Hygiene"),
    (r"\b(toilettenpapier|klopapier|taschentücher|tempo|küchenrolle|zewa|kosmetiktücher|wattepads|wattestäbchen|feuchttücher|windeln|pampers|tampons|binden|slipeinlagen|pflaster)\b", "Hygiene & Papierwaren", "Drogerie & Hygiene"),

    # Haushalt & Reinigung
    (r"\b(waschmittel|weichspüler|persil|ariel|lenor|spülmittel|spülmaschin\w*|geschirrspül\w*|finish|somat|pril|allzweckreiniger|badreiniger|wc[- ]?reiniger|glasreiniger|entkalker|scheuermilch|schwamm|lappen|müllbeutel|gefrierbeutel|alufolie|backpapier|frischhaltefolie|kerze|batterie|glühbirne|tragetasche|tüte)\b", "Haushalt & Reinigung", "Haushalt & Reinigung"),

    # Tierbedarf
    (r"\b(katzenfutter|hundefutter|katzenstreu|leckerli|whiskas|felix|sheba|pedigree|frolic|tiernahrung|vogelfutter)\b", "Tierbedarf", "Tierbedarf"),
]

# Names the AI likes to use for existing product groups: (word, category) -> group
GROUP_SYNONYMS: dict[tuple[str, str], str] = {
    ("dessert", "Milchprodukte & Eier"): "Milchdessert",
    ("desserts", "Milchprodukte & Eier"): "Milchdessert",
    ("pudding", "Milchprodukte & Eier"): "Milchdessert",
    ("ei", "Milchprodukte & Eier"): "Eier",
    ("skyr", "Milchprodukte & Eier"): "Joghurt & Quark",
    ("fleisch", "Fleisch & Wurst"): "Frischfleisch",
    ("rindfleisch", "Fleisch & Wurst"): "Frischfleisch",
    ("schweinefleisch", "Fleisch & Wurst"): "Frischfleisch",
    ("schinken", "Fleisch & Wurst"): "Wurst & Aufschnitt",
    ("salami", "Fleisch & Wurst"): "Wurst & Aufschnitt",
    ("cornflakes", "Grundnahrungsmittel & Konserven"): "Müsli & Cerealien",
    ("süßigkeit", "Süßwaren & Snacks"): "Süßigkeiten & Kekse",
    ("keks", "Süßwaren & Snacks"): "Süßigkeiten & Kekse",
    ("limonade", "Getränke Alkoholfrei"): "Softdrinks & Schorle",
    ("softdrink", "Getränke Alkoholfrei"): "Softdrinks & Schorle",
    ("mineralwasser", "Getränke Alkoholfrei"): "Wasser",
    ("apfel", "Obst & Gemüse"): "Äpfel",
    ("banane", "Obst & Gemüse"): "Bananen",
    ("tomate", "Obst & Gemüse"): "Tomaten",
    ("gurke", "Obst & Gemüse"): "Gurken",
    ("kartoffel", "Obst & Gemüse"): "Kartoffeln",
    ("zwiebel", "Obst & Gemüse"): "Zwiebeln & Knoblauch",
    ("möhren", "Obst & Gemüse"): "Karotten",
    ("karotte", "Obst & Gemüse"): "Karotten",
}


def _group_words(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-zäöüß]+", name.lower()) if w not in {"sonstiges", "und"}]


PRODUCT_GROUPS: list[tuple[str, str]] = list(
    dict.fromkeys((group, category) for _pattern, group, category in [*STRONG_RULES, *BUILTIN_RULES])
)


def unify_product_group(group: str, category: str) -> str:
    """Map a free-form group name to the established one of the same category, if that is unambiguous."""
    same_category = [g for g, c in PRODUCT_GROUPS if c == category]
    for known in same_category:
        if known.lower() == group.strip().lower():
            return known
    found = set()
    for word in _group_words(group):
        synonym = GROUP_SYNONYMS.get((word, category))
        found.update([synonym] if synonym else [g for g in same_category if word in _group_words(g)])
    return found.pop() if len(found) == 1 else group


# Common brand / packaging prefixes & suffixes to strip when creating fallback product groups
BRAND_PREFIXES = re.compile(
    r"^(ja!|gut\s*&\s*günstig|g&g|k-classic|k-bio|rewe\s*(beste\s*wahl|bio|feine\s*welt)?|"
    r"edeka(\s*bio)?|alnatura|bio|dm\s*bio|balea|denkmit|isana|milbona|solevita|freeway|"
    r"alesto|w5|cien|tandil|milsani|gut\s*drei\s*eichen|rio\s*d'oro|penny|netto|"
    r"orig\.?|frisch\w*|dt\.?|ital\.?)\s+",
    re.IGNORECASE,
)

UNIT_SUFFIX = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:x\s*\d+(?:[.,]\d+)?)?\s*(?:kg|g|mg|ml|cl|l|stk|st|er|pack|pck|beutel|dose|fl|%)\b",
    re.IGNORECASE,
)


def normalize_fallback_group(raw_name: str) -> str:
    """Create a clean readable fallback product group name from a raw receipt item string."""
    cleaned = raw_name.strip()
    cleaned = re.sub(r"[*_#@]+", " ", cleaned)
    # Strip trailing tax letters or codes
    cleaned = re.sub(r"\s+[A-D12]$", "", cleaned)
    # Repeatedly strip known supermarket private-label prefixes
    for _ in range(3):
        next_cleaned = BRAND_PREFIXES.sub("", cleaned).strip()
        if next_cleaned == cleaned:
            break
        cleaned = next_cleaned
    cleaned = UNIT_SUFFIX.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -.,/()")
    if not cleaned:
        cleaned = raw_name.strip()
    # Keep first 3 meaningful words for grouping
    words = cleaned.split()
    short = " ".join(words[:3]) if len(words) > 3 else cleaned
    return short.title() if short.isupper() else short


def match_strong_rule(raw_name: str) -> tuple[str, str] | None:
    """Return (category, product_group) for unambiguous brands and abbreviations, or None."""
    for pattern, product_group, category in STRONG_RULES:
        if re.search(pattern, raw_name, re.IGNORECASE):
            return category, product_group
    return None


def match_custom_rule(raw_name: str, custom_rules: Iterable[CustomRule]) -> tuple[str, str] | None:
    """Return (category, product_group) of the best matching user rule, or None."""
    text = raw_name.strip()
    lower = text.lower()
    for rule in sorted(custom_rules, key=lambda r: (-r.priority, r.id)):
        pat = rule.pattern.strip()
        if not pat:
            continue
        if rule.match_type == "exact":
            matched = lower == pat.lower()
        elif rule.match_type == "regex":
            try:
                matched = bool(re.search(pat, text, re.IGNORECASE))
            except re.error:
                matched = False
        else:  # contains
            matched = pat.lower() in lower
        if matched:
            group = rule.product_group.strip() if rule.product_group else normalize_fallback_group(text)
            return rule.category, group
    return None


def categorize_item(
    raw_name: str,
    custom_rules: Iterable[CustomRule] = (),
    is_deposit: bool = False,
    is_discount: bool = False,
) -> tuple[str, str]:
    """Return (category, product_group) for a receipt line item.

    Custom user rules always take precedence over built-in rules.
    """
    text = raw_name.strip()

    # 1. Check user-defined custom rules ordered by priority descending
    custom = match_custom_rule(text, custom_rules)
    if custom:
        return custom

    # 2. Explicit flags from parser
    if is_deposit:
        return "Pfand & Leergut", "Pfand & Leergut"
    if is_discount:
        return "Rabatte & Coupons", "Rabatt / Coupon"

    # 3. Built-in German supermarket rules
    strong = match_strong_rule(text)
    if strong:
        return strong
    for pattern, product_group, category in BUILTIN_RULES:
        if re.search(pattern, text, re.IGNORECASE):
            return category, product_group

    # 4. Fallback
    return "Sonstiges", normalize_fallback_group(text)
