#!/usr/bin/env python3
"""
Coletor de sinais de MERS-CoV para o painel estático.

Somente biblioteca padrão. Fontes: API OData da OMS (Disease Outbreak News),
feeds RSS do ECDC e Google News RSS em vários idiomas.

Regras duras (ver README.md):
- Oficial e mídia nunca são somados; sinais de mídia nunca viram total.
- Ausência de relato é None ("sem relato"), nunca zero.
- Número só é extraído com padrão estrito junto a palavra-chave
  (confirmados/suspeitos/mortes e equivalentes), com teto de sanidade,
  rejeição de anos e percentuais, e mortes <= confirmados no mesmo relato.
  Número reprovado vira "relato sem número confiável" (numbers = None).
- Falha de uma fonte não derruba as outras nem apaga dados existentes.
- Se a rede falhar totalmente, mantém os arquivos e sai com código 0.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SIGNALS_PATH = DATA_DIR / "signals.json"
META_PATH = DATA_DIR / "meta.json"

USER_AGENT = "PainelMERS/1.0 (painel publico de acompanhamento; coleta de feeds publicos)"
TIMEOUT_SECONDS = 25
MAX_SIGNALS = 300
MAX_AGE_DAYS = 180  # sinais são recentes; histórico oficial vive em official.json
MAX_MEDIA_PER_DOMAIN = 6  # evita agregador que republica a mesma nota traduzida
MAX_PLAUSIBLE_PER_REPORT = 1000  # teto de sanidade por relato

# ---------------------------------------------------------------------------
# Fontes
# ---------------------------------------------------------------------------

# Filtro no título: sem ele, o informe do Catar ("13/11/2026") ficava fora dos
# 100 itens mais recentes da API e nunca entrava no painel.
WHO_ODA_URL = (
    "https://www.who.int/api/news/diseaseoutbreaknews"
    "?$top=50&$orderby=PublicationDateAndTime%20desc"
    "&$select=Title,UrlName,PublicationDateAndTime,Summary"
    "&$filter=contains(Title,'Middle%20East%20respiratory%20syndrome')"
)

ECDC_FEEDS = [
    ("ECDC (taxonomia 1505)", "https://www.ecdc.europa.eu/en/taxonomy/term/1505/feed"),
    ("ECDC (taxonomia 1307)", "https://www.ecdc.europa.eu/en/taxonomy/term/1307/feed"),
]


def google_news_url(query: str, hl: str, gl: str, ceid: str) -> str:
    q = urllib.parse.quote(query)
    return f"https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ceid}"


GOOGLE_NEWS_FEEDS = [
    ("Google News (pt)", google_news_url(
        'MERS-CoV OR "síndrome respiratória do Oriente Médio"', "pt-BR", "BR", "BR:pt-419")),
    ("Google News (en)", google_news_url(
        'MERS-CoV OR "Middle East respiratory syndrome"', "en-US", "US", "US:en")),
    ("Google News (es)", google_news_url(
        'MERS-CoV OR "síndrome respiratorio de Oriente Medio"', "es-419", "MX", "MX:es-419")),
    ("Google News (de)", google_news_url(
        'MERS-CoV OR "Middle East Respiratory Syndrome"', "de", "DE", "DE:de")),
    ("Google News (fr)", google_news_url(
        'MERS-CoV OR "syndrome respiratoire du Moyen-Orient"', "fr", "FR", "FR:fr")),
]

MERS_KEYWORDS = (
    "mers-cov", "mers cov", "middle east respiratory syndrome",
    "síndrome respiratória do oriente médio", "sindrome respiratoria do oriente medio",
    "síndrome respiratorio de oriente medio", "sindrome respiratorio de oriente medio",
    "syndrome respiratoire du moyen-orient", "mers coronavirus", "coronavírus mers",
    "coronavirus mers",
)


def mentions_mers(text: str) -> bool:
    low = text.lower()
    if any(k in low for k in MERS_KEYWORDS):
        return True
    # "MERS" isolado, maiúsculas no original ou cercado por contexto respiratório.
    if re.search(r"\bMERS\b", text):
        return True
    return False


# ---------------------------------------------------------------------------
# Classificação oficial x mídia
# ---------------------------------------------------------------------------

OFFICIAL_HOSTS = {"who.int", "ecdc.europa.eu"}
OFFICIAL_SUFFIXES = (
    ".gov", ".gob", ".gov.br", ".gov.uk", ".gouv.fr", ".gob.es", ".gov.au",
    ".gov.cn", ".go.jp", ".go.kr", ".gov.sa", ".gov.qa", ".gov.ae", ".gov.tr",
    ".gov.eg", ".gov.jo", ".gov.lb", ".gov.om", ".gov.kw", ".gov.bh",
    ".gov.ye", ".gov.ir", ".gov.pk", ".gov.in", ".gov.ph", ".gov.my",
    ".gov.th", ".gov.tn", ".gov.dz", ".gov.gr", ".gov.it", ".gov.at",
    ".gov.de", ".gov.nl", ".gov.us", ".mil", ".int",
)
# .int é amplo; só conta como oficial se for agência conhecida:
INT_OFFICIAL = {"who.int", "paho.org", "un.org", "news.un.org"}


def host_of(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def is_official_domain(host: str) -> bool:
    host = host.lower().removeprefix("www.")
    if not host:
        return False
    if host in OFFICIAL_HOSTS or host in INT_OFFICIAL:
        return True
    if host.endswith(".who.int") or host.endswith(".ecdc.europa.eu"):
        return True
    if host.endswith(".int"):
        return host in INT_OFFICIAL
    for suffix in OFFICIAL_SUFFIXES:
        if suffix == ".int":
            continue
        if host.endswith(suffix) or (suffix + ".") in host:
            return True
    # padrões como saude.gov.br, minsalud.gob.ar já cobertos; *.gov.* genérico:
    if re.search(r"(^|\.)(gov|gob|gouv)\.[a-z]{2}$", host):
        return True
    return False


def classify(url: str, source_url: str | None = None) -> str:
    """'official' ou 'media', pelo domínio da fonte (não do agregador)."""
    for candidate in (source_url, url):
        if candidate:
            host = host_of(candidate)
            if host and "news.google." not in host:
                return "official" if is_official_domain(host) else "media"
    return "media"


# ---------------------------------------------------------------------------
# Local (para ligar sinal de mídia à confirmação oficial do mesmo local)
# ---------------------------------------------------------------------------

LOCATIONS = [
    ("urumqi-cn", "Urumqi, Xinjiang, China",
     ("urumqi", "ürümqi", "xinjiang")),
    ("china", "China", ("china", "pequim", "beijing", "beijing")),
    ("saudi-arabia", "Arábia Saudita",
     ("saudi arabia", "arábia saudita", "arabia saudita", "saudi-arabien",
      "arabie saoudite", "riyadh", "riade")),
    ("qatar", "Catar", ("qatar", "catar", "doha")),
    ("south-korea", "Coreia do Sul",
     ("south korea", "coreia do sul", "korea", "seul", "seoul")),
    ("uae", "Emirados Árabes Unidos",
     ("united arab emirates", "emirados árabes", "emirates", "abu dhabi", "dubai")),
    ("jordan", "Jordânia", ("jordan", "jordânia", "jordania", "amman", "amã")),
    ("oman", "Omã", ("oman", "omã", "muscat", "mascate")),
    ("iran", "Irã", ("iran", "irã", "tehran", "teerã")),
    ("kazakhstan", "Cazaquistão", ("kazakhstan", "cazaquistão", "cazaquistao")),
    ("brazil", "Brasil", ("brasil", "brazil", "brazilian", "brasileir")),
]


def detect_location(text: str) -> tuple[str, str] | None:
    low = text.lower()
    for key, label, needles in LOCATIONS:
        if any(n in low for n in needles):
            return key, label
    return None


def same_location(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    # Urumqi é China: confirmação oficial da China cobre sinal de Urumqi e vice-versa.
    return {a, b} == {"urumqi-cn", "china"}


# ---------------------------------------------------------------------------
# Extração estrita de números
# ---------------------------------------------------------------------------

NUMBER_WORDS = {
    # português
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "três": 3, "tres": 3,
    "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9,
    "dez": 10, "onze": 11, "doze": 12, "treze": 13, "quatorze": 14,
    "catorze": 14, "quinze": 15, "dezesseis": 16, "dezessete": 17,
    "dezoito": 18, "dezenove": 19, "vinte": 20,
    # inglês
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20,
    # espanhol (bônus)
    "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6,
    "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
}

# Palavras-chave por categoria. Ordem importa: mais específicas primeiro.
CATEGORY_KEYWORDS = {
    "confirmed": (
        "casos confirmados", "caso confirmado", "confirmados", "confirmado",
        "confirmed cases", "confirmed case", "confirmed infections",
        "laboratory-confirmed", "lab-confirmed", "casos confirmados",
        "cas confirmés", "bestätigte fälle", "bestätigten fälle",
    ),
    "suspected": (
        "casos suspeitos", "caso suspeito", "suspeitos", "suspeito",
        "suspected cases", "suspected case", "casos sospechosos",
        "cas suspects", "verdachtsfälle", "verdachtsfall",
    ),
    "deaths": (
        "mortes", "morte", "óbitos", "óbito", "obitos", "obito",
        "deaths", "death", "fatalities", "fatality", "died",
        "muertos", "muertes", "fallecidos", "décès", "morts", "todesfälle",
    ),
}

_NUM_TOKEN = r"(?:\d{1,3}(?:[.\s]\d{3})+|\d+|" + "|".join(
    sorted(NUMBER_WORDS, key=len, reverse=True)) + r")"


def _parse_number_token(token: str) -> int | None:
    token = token.strip().lower()
    if token in NUMBER_WORDS:
        return NUMBER_WORDS[token]
    digits = re.sub(r"[.\s]", "", token)
    if digits.isdigit():
        return int(digits)
    return None


def _plausible(value: int, following_text: str) -> bool:
    """Teto de sanidade, rejeição de ano e de percentual."""
    if value < 0 or value > MAX_PLAUSIBLE_PER_REPORT:
        return False
    if 1900 <= value <= 2100:  # parece ano, não contagem
        return False
    if following_text.lstrip().startswith("%"):
        return False
    return True


def extract_numbers(text: str) -> dict:
    """
    Extrai {confirmed, suspected, deaths} (int ou None) de um relato.

    Só aceita número colado à palavra-chave (antes ou depois, com no máximo
    duas palavras curtas entre eles, ex.: "três casos confirmados",
    "confirmed cases: 3", "incluindo uma morte").
    Retorna também 'reliable': False se algum número candidato foi reprovado
    pelas regras de sanidade (o relato inteiro fica sem número confiável).
    """
    low = " " + re.sub(r"\s+", " ", text.lower()) + " "
    found: dict[str, int | None] = {"confirmed": None, "suspected": None, "deaths": None}
    reliable = True

    for category, keywords in CATEGORY_KEYWORDS.items():
        kw_alt = "|".join(re.escape(k) for k in sorted(keywords, key=len, reverse=True))
        patterns = [
            # número [até 2 palavras curtas] palavra-chave
            re.compile(
                r"\b(" + _NUM_TOKEN + r")\b(\s+(?:de|of|casos|cases|infecções|infections|"
                r"pessoas|people|pacientes|patients))?\s+(?:" + kw_alt + r")\b"),
            # palavra-chave [:] número
            re.compile(r"\b(?:" + kw_alt + r")\s*[:\-–]?\s*(" + _NUM_TOKEN + r")\b"),
        ]
        for pattern in patterns:
            for match in pattern.finditer(low):
                token = match.group(1)
                value = _parse_number_token(token)
                if value is None:
                    continue
                following = low[match.end(1):match.end(1) + 3]
                if not _plausible(value, following):
                    reliable = False
                    continue
                if found[category] is None:
                    found[category] = value
                elif found[category] != value:
                    # dois números diferentes para a mesma categoria no mesmo
                    # relato: não dá para saber qual vale.
                    reliable = False
            if found[category] is not None:
                break

    # mortes <= confirmados quando ambos vêm do mesmo relato
    if (found["confirmed"] is not None and found["deaths"] is not None
            and found["deaths"] > found["confirmed"]):
        reliable = False

    if not reliable:
        return {"confirmed": None, "suspected": None, "deaths": None, "reliable": False}
    return {**found, "reliable": True}


# ---------------------------------------------------------------------------
# Deduplicação
# ---------------------------------------------------------------------------

def normalize_url(url: str) -> str:
    try:
        parts = urllib.parse.urlparse(url.strip())
    except ValueError:
        return url.strip().lower()
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query = [(k, v) for k, v in query
             if not k.lower().startswith(("utm_", "fbclid", "gclid"))]
    rebuilt = urllib.parse.urlunparse((
        parts.scheme.lower(), (parts.hostname or "").lower(),
        parts.path.rstrip("/") or "/", "",
        urllib.parse.urlencode(sorted(query)), "",
    ))
    return rebuilt


def normalize_title(title: str) -> str:
    # Remove sufixo " - Fonte" típico do Google News, mas nunca quando o
    # sufixo é um local: "MERS - China" e "MERS – Qatar" são informes
    # diferentes, e apagar o local fundia os dois na deduplicação.
    match = re.search(r"\s+[-–—]\s+([^-–—]{2,60})$", title.strip())
    if match:
        suffix = match.group(1).strip().lower()
        location_words = {needle for _, _, needles in LOCATIONS for needle in needles}
        if not any(word in suffix for word in location_words):
            title = title.strip()[:match.start()]
    decomposed = unicodedata.normalize("NFKD", title.lower())
    ascii_only = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", ascii_only).strip()


def titles_similar(a: str, b: str) -> bool:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    tokens_a, tokens_b = set(na.split()), set(nb.split())
    if len(tokens_a) < 4 or len(tokens_b) < 4:
        return False
    jaccard = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
    return jaccard >= 0.85


def dedupe(signals: list[dict]) -> list[dict]:
    kept: list[dict] = []
    seen_urls: set[str] = set()
    for signal in signals:
        norm = normalize_url(signal["url"])
        if norm in seen_urls:
            continue
        if any(titles_similar(signal["title"], other["title"]) for other in kept):
            continue
        seen_urls.add(norm)
        kept.append(signal)
    return kept


# ---------------------------------------------------------------------------
# Busca e parsing das fontes
# ---------------------------------------------------------------------------

def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/rss+xml, application/xml, text/xml, */*",
    })
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read()


def strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "").strip()


def parse_date(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    # ISO 8601
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        pass
    # RFC 822 (RSS)
    try:
        dt = parsedate_to_datetime(value)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError):
        pass
    return None


def quote_dates(text: str) -> str:
    # Regra do repositório: toda data citada vem entre aspas duplas.
    return re.sub(r'(?<!")(\b\d{2}/\d{2}/\d{4}\b)(?!")', r'"\1"', text)


def make_signal(title: str, url: str, published_at: str | None,
                source_name: str, source_url: str | None,
                body_for_extraction: str, collected_at: str) -> dict | None:
    title = quote_dates(re.sub(r"\s+", " ", strip_html(title)).strip())
    if not title or not url:
        return None
    if not mentions_mers(title + " " + body_for_extraction):
        return None
    tier = classify(url, source_url)
    numbers = extract_numbers(title + ". " + body_for_extraction)
    location = detect_location(title + " " + body_for_extraction)
    signal_id = hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()[:16]
    return {
        "id": signal_id,
        "title": title,
        "url": url,
        "source_name": source_name,
        "source_domain": host_of(source_url or url),
        "tier": tier,  # "official" | "media" — nunca somados
        "status": "official" if tier == "official"
                  else "reported_awaiting_official_confirmation",
        "published_at": published_at,
        "collected_at": collected_at,
        "location_key": location[0] if location else None,
        "location_label": location[1] if location else None,
        "numbers": {
            "confirmed": numbers["confirmed"],
            "suspected": numbers["suspected"],
            "deaths": numbers["deaths"],
        },
        "numbers_reliable": numbers["reliable"],
        "confirmed_by": None,
    }


def collect_who(collected_at: str) -> list[dict]:
    raw = fetch(WHO_ODA_URL)
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    items = payload.get("value", []) if isinstance(payload, dict) else []
    signals = []
    for item in items:
        title = item.get("Title") or ""
        url_name = item.get("UrlName") or ""
        url = item.get("Url") or (
            f"https://www.who.int/emergencies/disease-outbreak-news/item/{url_name}"
            if url_name else "https://www.who.int/emergencies/disease-outbreak-news")
        summary = strip_html(item.get("Summary") or "")
        signal = make_signal(
            title=title, url=url,
            published_at=parse_date(item.get("PublicationDateAndTime")),
            source_name="OMS — Disease Outbreak News",
            source_url="https://www.who.int",
            body_for_extraction=summary,
            collected_at=collected_at,
        )
        if signal:
            signals.append(signal)
    return signals


def collect_rss(name: str, url: str, collected_at: str) -> list[dict]:
    raw = fetch(url)
    root = ET.fromstring(raw)
    signals = []
    for item in root.iter("item"):
        def text_of(tag: str) -> str:
            element = item.find(tag)
            return (element.text or "").strip() if element is not None else ""

        title = text_of("title")
        link = text_of("link")
        description = strip_html(text_of("description"))
        published = parse_date(text_of("pubDate") or text_of("date"))
        source_element = item.find("source")
        source_name = name
        source_url = None
        if source_element is not None:
            if source_element.text and source_element.text.strip():
                source_name = source_element.text.strip()
            source_url = source_element.get("url")
        signal = make_signal(
            title=title, url=link, published_at=published,
            source_name=source_name, source_url=source_url,
            body_for_extraction=description, collected_at=collected_at,
        )
        if signal:
            signals.append(signal)
    return signals


# ---------------------------------------------------------------------------
# Confirmação oficial por local
# ---------------------------------------------------------------------------

def apply_official_confirmation(signals: list[dict]) -> list[dict]:
    officials = [s for s in signals if s["tier"] == "official" and s["location_key"]]
    for signal in signals:
        if signal["tier"] != "media" or not signal["location_key"]:
            continue
        for official in officials:
            if not same_location(signal["location_key"], official["location_key"]):
                continue
            # confirmação oficial precisa ser do mesmo período ou posterior
            # (tolerância de 45 dias para relatos que antecipam o informe).
            sig_date = signal.get("published_at") or ""
            off_date = official.get("published_at") or ""
            if sig_date and off_date:
                try:
                    delta_days = (
                        datetime.fromisoformat(off_date)
                        - datetime.fromisoformat(sig_date)).days
                except ValueError:
                    delta_days = 0
                # Janela: relato até 45 dias antes do informe oficial, ou
                # até 30 dias depois dele (cobertura do mesmo evento).
                # Fora disso, é outro episódio: não marcar como confirmado.
                if delta_days < -30 or delta_days > 45:
                    continue
            signal["status"] = "confirmed_by_official"
            signal["confirmed_by"] = {
                "source_name": official["source_name"],
                "url": official["url"],
                "published_at": official["published_at"],
            }
            break
    return signals



def is_recent(signal: dict, collected_at: str) -> bool:
    published = signal.get("published_at")
    if not published:
        return True
    try:
        age_days = (datetime.fromisoformat(collected_at)
                    - datetime.fromisoformat(published)).days
    except ValueError:
        return True
    return age_days <= MAX_AGE_DAYS


def cap_media_per_domain(signals: list[dict]) -> list[dict]:
    """Limita sinais de mídia por domínio (os mais recentes primeiro).

    Agregadores que republicam a mesma nota traduzida em vários idiomas
    inundariam o painel; oficiais não têm limite.
    """
    counts: dict[str, int] = {}
    kept = []
    for signal in signals:
        if signal["tier"] == "media":
            domain = signal.get("source_domain") or ""
            counts[domain] = counts.get(domain, 0) + 1
            if counts[domain] > MAX_MEDIA_PER_DOMAIN:
                continue
        kept.append(signal)
    return kept

# ---------------------------------------------------------------------------
# Persistência
# ---------------------------------------------------------------------------

def load_existing_signals() -> list[dict]:
    if SIGNALS_PATH.exists():
        try:
            payload = json.loads(SIGNALS_PATH.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return payload.get("signals", [])
            if isinstance(payload, list):
                return payload
        except (json.JSONDecodeError, OSError):
            return []
    return []


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def sort_key(signal: dict) -> str:
    return signal.get("published_at") or signal.get("collected_at") or ""


def main() -> int:
    collected_at = datetime.now(timezone.utc).isoformat()
    existing = load_existing_signals()

    sources_meta: list[dict] = []
    fresh: list[dict] = []

    collectors = [("OMS — Disease Outbreak News (API OData)",
                   lambda: collect_who(collected_at))]
    collectors += [(name, (lambda n, u: lambda: collect_rss(n, u, collected_at))(name, url))
                   for name, url in ECDC_FEEDS + GOOGLE_NEWS_FEEDS]

    for name, collector in collectors:
        try:
            found = [sig for sig in collector() if is_recent(sig, collected_at)]
            fresh.extend(found)
            sources_meta.append({"source": name, "ok": True,
                                 "signals_found": len(found), "error": None})
        except Exception as exc:  # falha de uma fonte não derruba as outras
            sources_meta.append({"source": name, "ok": False,
                                 "signals_found": 0,
                                 "error": f"{type(exc).__name__}: {exc}"[:300]})

    any_ok = any(s["ok"] for s in sources_meta)

    if not any_ok:
        # Rede totalmente indisponível: mantém dados, registra e sai com 0.
        write_json(META_PATH, {
            "last_collection_at": collected_at,
            "status": "network_unavailable_existing_data_kept",
            "sources": sources_meta,
            "signals_total": len(existing),
        })
        print("Coleta sem rede: dados existentes mantidos.", file=sys.stderr)
        return 0

    merged = dedupe(fresh + existing)
    merged.sort(key=sort_key, reverse=True)
    merged = cap_media_per_domain(merged)
    merged = apply_official_confirmation(merged)
    merged = merged[:MAX_SIGNALS]

    write_json(SIGNALS_PATH, {
        "generated_at": collected_at,
        "note": ("Sinais de imprensa e informes oficiais, sempre separados. "
                 "Ausência de número = sem relato confiável, nunca zero. "
                 "Números de mídia não entram nos totais oficiais."),
        "signals": merged,
    })
    write_json(META_PATH, {
        "last_collection_at": collected_at,
        "status": "ok" if all(s["ok"] for s in sources_meta) else "partial",
        "sources": sources_meta,
        "signals_total": len(merged),
        "signals_official": sum(1 for s in merged if s["tier"] == "official"),
        "signals_media": sum(1 for s in merged if s["tier"] == "media"),
    })
    print(f"Coleta concluída: {len(merged)} sinais "
          f"({sum(1 for s in merged if s['tier'] == 'official')} oficiais, "
          f"{sum(1 for s in merged if s['tier'] == 'media')} de mídia).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
