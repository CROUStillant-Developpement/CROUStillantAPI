import json
import re
from datetime import date, timedelta

from croustillant_classifier import occurrence_type
from croustillant_classifier.parse import fold


# Les 14 allergènes majeurs (règlement UE 1169/2011), mêmes identifiants que la table ALLERGENE
ALLERGENES = {
    1: ("GLUTEN", "Céréales contenant du gluten"),
    2: ("CRUSTACES", "Crustacés"),
    3: ("OEUFS", "Œufs"),
    4: ("POISSONS", "Poissons"),
    5: ("ARACHIDES", "Arachides"),
    6: ("SOJA", "Soja"),
    7: ("LAIT", "Lait"),
    8: ("FRUITS_A_COQUE", "Fruits à coque"),
    9: ("CELERI", "Céleri"),
    10: ("MOUTARDE", "Moutarde"),
    11: ("SESAME", "Graines de sésame"),
    12: ("SULFITES", "Dioxyde de soufre et sulfites"),
    13: ("LUPIN", "Lupin"),
    14: ("MOLLUSQUES", "Mollusques"),
}


def format_allergenes(ids: list[int] | None) -> list[dict]:
    """
    Convertit les identifiants d'allergènes déclarés dans un libellé en objets lisibles.

    Ces allergènes sont écrits par le restaurant du CROUS lui-même ("(1.3.7)") : ils font
    autorité et sont donc marqués vérifiés, contrairement aux allergènes déduits.

    :param ids: Les identifiants (ALLERGENE.IDALLERGENE)
    :return: Les allergènes
    """
    return [
        {"code": ALLERGENES[i][0], "libelle": ALLERGENES[i][1], "source": "CROUS", "verifie": True}
        for i in sorted(set(ids or []))
        if i in ALLERGENES
    ]


def format_analyse(row, tpcat: str | None = None) -> dict | None:
    """
    Formate l'analyse d'un plat (colonnes `PLAT_ANALYSE_COLUMNS`, voir `entities/plats.py`).

    Le type d'un composant est celui du plat canonique, éventuellement réinterprété par la
    catégorie du menu où il est servi (une pizza servie en « Entrées » est une entrée).

    :param row: La ligne retournée par la base de données
    :param tpcat: La catégorie du menu (None hors menu)
    :return: L'analyse, ou None si le plat n'a pas encore été analysé
    """
    if row.get("nature") is None:
        return None

    composants = row.get("composants") or []
    if isinstance(composants, str):
        composants = json.loads(composants)

    composants = [
        {
            "code": c["code"],
            "libelle": c["libelle"],
            "type": occurrence_type(c["type"], tpcat, main_component=i == 0),
            "type_defaut": c["type"],
            "vegetarien": c["vegetarien"],
        }
        for i, c in enumerate(composants)
    ]

    return {
        "nature": row.get("nature"),
        "type_info": row.get("type_info"),
        "libelle": row.get("libelle_net"),
        "type": composants[0]["type"] if composants else None,
        "points": row.get("points"),
        "prix": list(row.get("prix") or []),
        "allergenes_declares": format_allergenes(row.get("allergenes")),
        # le plat entier est végétarien si tous ses composants le sont
        # ("Cordon bleu, falafel (vg)" ne l'est pas, même s'il mentionne VG)
        "vegetarien": all(c["vegetarien"] for c in composants) if composants else bool(row.get("vegetarien")),
        "origines": list(row.get("origines") or []),
        "labels": list(row.get("labels") or []),
        "composants": composants,
    }


def format_canonique(row) -> dict:
    """
    Résumé d'un plat canonique (PLAT_CANONIQUE).

    :param row: Ligne contenant IDPC, LIBELLE, TYPE_PLAT, VEGETARIEN et SOURCE
    :return: Le plat canonique
    """
    return {
        "code": row.get("idpc"),
        "libelle": row.get("libelle"),
        "type": row.get("type_plat"),
        "vegetarien": row.get("vegetarien"),
        "verifie": row.get("source") == "humain",
    }


# Jour habituel : seulement si un jour de la semaine concentre nettement les services
# (sur 5 jours ouvrés, une répartition uniforme donne 20 % par jour)
USUAL_DAY_MIN_SHARE = 0.35
USUAL_DAY_MIN_TOTAL = 5


def usual_day(jours: dict[int, int]) -> int | None:
    """
    Jour de la semaine où le plat est le plus souvent servi, s'il se détache nettement.

    :param jours: Nombre de services par jour ISO (1 = lundi ... 7 = dimanche)
    :return: Le jour ISO, ou None si aucun jour ne se détache
    """
    total = sum(jours.values())
    if total < USUAL_DAY_MIN_TOTAL:
        return None
    day, count = max(jours.items(), key=lambda kv: (kv[1], -kv[0]))
    return day if count / total >= USUAL_DAY_MIN_SHARE else None


# Restaurant « régulièrement végétarien » : un plat principal annoncé végétarien au moins un jour
# de menu sur deux, sur une période assez longue pour ne pas dépendre d'une seule semaine
VEGETARIAN_DAYS = 28
VEGETARIAN_MIN_SHARE = 0.5
VEGETARIAN_MIN_DAYS = 4


def is_regularly_vegetarian(jours: int, jours_vegetariens: int) -> bool:
    """
    Indique si un restaurant propose régulièrement un plat principal annoncé végétarien.

    :param jours: Nombre de jours avec un menu sur la période
    :param jours_vegetariens: Nombre de ces jours avec un plat principal annoncé végétarien
    :return: True si le restaurant est régulièrement végétarien
    """
    return jours >= VEGETARIAN_MIN_DAYS and jours_vegetariens / jours >= VEGETARIAN_MIN_SHARE


# Recherche de plats : mots ignorés, nombre de termes et longueur minimale d'un terme
_SEARCH_STOPWORDS = {"de", "du", "des", "la", "le", "les", "l", "d", "au", "aux", "a", "et", "ou", "en", "un", "une"}
SEARCH_MAX_TERMS = 6
SEARCH_MIN_LENGTH = 2


def search_terms(query: str) -> list[str]:
    """
    Termes d'une recherche de plat, comparables aux clés canoniques : sans accents, en minuscules,
    sans mots outils et au singulier ("Pâtes à la crème" → ["pate", "creme"]).

    :param query: La recherche telle que saisie
    :return: Les termes (vide si la recherche est trop courte)
    """
    terms = []
    for word in re.findall(r"[a-z0-9]+", fold(query or "")):
        if word in _SEARCH_STOPWORDS or len(word) < SEARCH_MIN_LENGTH:
            continue
        # même règle que les clés canoniques : "frites" → "frite", sauf "ananas", "couscous"...
        if len(word) > 3 and word[-1] in "sx" and not word.endswith(("ss", "us", "is", "as")):
            word = word[:-1]
        if word not in terms:
            terms.append(word)
    return terms[:SEARCH_MAX_TERMS]


def week_bounds(today: date) -> tuple[date, date]:
    """
    Premier et dernier jour (lundi, dimanche) de la semaine en cours.

    :param today: La date du jour
    :return: Le lundi et le dimanche de la semaine
    """
    monday = today - timedelta(days=today.weekday())
    return monday, monday + timedelta(days=6)


# Types de plat listés sur la page des plats (AUTRE n'est jamais listé)
TYPES_LISTES = ("ENTREE", "PLAT", "ACCOMPAGNEMENT", "DESSERT", "FROMAGE", "BOISSON", "FORMULE")


def group_by_type(rows: list, extra) -> dict[str, list]:
    """
    Regroupe des plats canoniques par type (tous les types listés, vides compris).

    :param rows: Les lignes (triées par type puis par rang)
    :param extra: Fonction renvoyant les champs ajoutés au résumé d'un plat
    :return: Les plats par type
    """
    grouped: dict[str, list] = {t: [] for t in TYPES_LISTES}
    for row in rows:
        if row.get("type_plat") in grouped:
            grouped[row.get("type_plat")].append({**format_canonique(row), **extra(row)})
    return grouped
