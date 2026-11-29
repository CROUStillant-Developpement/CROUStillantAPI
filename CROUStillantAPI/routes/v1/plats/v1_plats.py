from ....components.ratelimit import ratelimit
from ....components.cache import cache
from ....components.response import JSON
from ....components.argument import Argument, inputs
from ....components.rules import Rules
from ....models.responses import (
    Plats, Plat, PlatsWithTotal, PlatCanonique, PlatCanoniqueStats, AnalysePlat,
    PlatsRecherche, PlatsTopTypes, PlatsPopulaires,
)
from ....models.components import AnalyseRequeteComponent
from ....utils.plat import format_analyse, format_allergenes, format_canonique, usual_day, search_terms, week_bounds, group_by_type
from ....utils.format import formatDate, formatIsoDate, getBoolFromString
from croustillant_classifier import VERSION, occurrence_type
from ....models.exceptions import RateLimited, BadRequest, NotFound
from sanic.response import JSONResponse
from sanic import Blueprint, Request
from sanic_ext import openapi
from datetime import datetime
from pytz import timezone
import json


bp = Blueprint(name="Plats", url_prefix="/plats", version=1, version_prefix="v")


# /plats
@bp.route("/", methods=["GET"])
@openapi.definition(
    summary="Liste des 100 derniers plats",
    description="Liste des 100 derniers plats canoniques (un plat réel, toutes écritures confondues) "
    "ajoutés à la base de données. Les informations (« Fermé », « Menu non communiqué »...) n'en font pas partie.",
    tag="Plats",
)
@openapi.response(
    status=200,
    content={"application/json": Plats},
    description="Liste des 100 derniers plats canoniques ajoutés à la base de données.",
)
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@ratelimit()
@cache(ttl=300)
async def getPlats(request: Request) -> JSONResponse:
    """
    Récupère les 100 derniers plats canoniques ajoutés à la base de données

    :return: Les plats canoniques
    """
    plats = await request.app.ctx.entities.plats.getLast(100)

    return JSON(
        request=request,
        success=True,
        data=[format_canonique(plat) for plat in plats],
        status=200,
    ).generate()


# /plats/{code}
@bp.route("/<code>", methods=["GET"])
@openapi.definition(
    summary="Détails d'un plat",
    description="Détails d'un plat en fonction de son code.",
    tag="Plats",
)
@openapi.response(
    status=200, content={"application/json": Plat}, description="Détails d'un plat."
)
@openapi.response(
    status=400,
    content={"application/json": BadRequest},
    description="L'ID du plat doit être un nombre.",
)
@openapi.response(
    status=404,
    content={"application/json": NotFound},
    description="Le plat n'existe pas.",
)
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@openapi.parameter(
    name="code",
    description="ID du plat",
    required=True,
    schema=int,
    location="path",
    example=1,
)
@ratelimit()
@inputs(
    Argument(
        name="code",
        description="ID du plat",
        methods={"code": Rules.integer},
        call=int,
        required=True,
        headers=False,
        allow_multiple=False,
        deprecated=False,
    )
)
@cache(ttl=300)
async def getPlat(request: Request, code: int) -> JSONResponse:
    """
    Retourne les détails d'un plat.

    :param code: ID du plat
    :return: Le plat
    """
    plat = await request.app.ctx.entities.plats.getOne(code)

    if plat is None:
        return JSON(
            request=request, success=False, status=404, message="Le plat n'existe pas."
        ).generate()

    return JSON(
        request=request,
        success=True,
        data={
            "code": plat.get("platid"),
            "libelle": plat.get("libelle"),
            "analyse": format_analyse(plat),
        },
        status=200,
    ).generate()


# /plats/top
@bp.route("/top", methods=["GET"])
@openapi.definition(
    summary="Top 100 des plats",
    description="Top 100 des plats canoniques les plus servis dans les restaurants CROUS, toutes écritures "
    "confondues (« Yaourt », « Yaourts »...). Un libellé contenant plusieurs plats (« Poisson pané, riz ») "
    "compte pour chacun d'eux ; les informations (« Fermé », « Menu non communiqué »...) ne sont pas comptées.",
    tag="Plats",
)
@openapi.response(
    status=200,
    content={"application/json": PlatsWithTotal},
    description="Top 100 des plats les plus servis.",
)
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@ratelimit()
@cache(ttl=60 * 60)  # 1 heure : agrégat sur toutes les compositions
async def getPlatTop(request: Request) -> JSONResponse:
    """
    Retourne le top 100 des plats canoniques.

    :return: Le top 100 des plats
    """
    plats = await request.app.ctx.entities.plats.getTop(100)

    return JSON(
        request=request,
        success=True,
        data=[{**format_canonique(plat), "total": plat.get("nb")} for plat in plats],
        status=200,
    ).generate()


# /plats/recherche
@bp.route("/recherche", methods=["GET"])
@openapi.definition(
    summary="Rechercher un plat",
    description="Recherche parmi les plats canoniques, sans tenir compte des accents, de la casse, "
    "des mots outils ni du pluriel (« pates creme » trouve « Pâtes à la crème »). Les plats désignés "
    "par le plus de libellés passent en premier.",
    tag="Plats",
)
@openapi.response(status=200, content={"application/json": PlatsRecherche}, description="Plats trouvés.")
@openapi.response(status=400, content={"application/json": BadRequest}, description="Paramètres invalides.")
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@openapi.parameter(name="q", description="Texte recherché (2 à 100 caractères)", required=True, schema=str,
                   location="query", example="pates creme")
@openapi.parameter(name="type", description="Type de plat", required=False, schema=str, location="query",
                   example="PLAT")
@openapi.parameter(name="vegetarien", description="Seulement les plats annoncés végétariens", required=False,
                   schema=bool, location="query", example=False)
@openapi.parameter(name="limite", description="Nombre de résultats (1 à 50, 20 par défaut)", required=False,
                   schema=int, location="query", example=20)
@ratelimit()
@inputs(
    Argument(name="q", description="Texte recherché", methods={"q": Rules.search}, call=str, required=True,
             headers=False, allow_multiple=False, deprecated=False),
    Argument(name="type", description="Type de plat", methods={"type": Rules.type_plat}, call=str,
             required=False, headers=False, allow_multiple=False, deprecated=False),
    Argument(name="vegetarien", description="Seulement les plats végétariens",
             methods={"vegetarien": Rules.boolean}, call=getBoolFromString, required=False, headers=False,
             allow_multiple=False, deprecated=False),
    Argument(name="limite", description="Nombre de résultats", methods={"limite": Rules.limit_50}, call=int,
             required=False, headers=False, allow_multiple=False, deprecated=False),
)
@cache(ttl=60 * 10)
async def getPlatsRecherche(
    request: Request, q: str, type: str | None = None, vegetarien: bool | None = None, limite: int | None = None
) -> JSONResponse:
    """
    Recherche des plats canoniques.

    :param q: Le texte recherché
    :param type: Type de plat (optionnel)
    :param vegetarien: Seulement les plats végétariens (optionnel)
    :param limite: Nombre de résultats (optionnel)
    :return: Les plats trouvés
    """
    terms = search_terms(q)
    if not terms:
        return JSON(request=request, success=True, data=[], status=200).generate()

    rows = await request.app.ctx.entities.plats.search(terms, type, bool(vegetarien), limite or 20)
    return JSON(
        request=request,
        success=True,
        data=[{**format_canonique(row), "nb_libelles": row.get("nb_libelles")} for row in rows],
        status=200,
    ).generate()


# /plats/top/types
@bp.route("/top/types", methods=["GET"])
@openapi.definition(
    summary="Plats les plus servis par type",
    description="Pour chaque type (entrées, plats, desserts...), les 20 plats canoniques les plus servis "
    "dans les restaurants CROUS, toutes écritures confondues (même décompte que /plats/top).",
    tag="Plats",
)
@openapi.response(status=200, content={"application/json": PlatsTopTypes},
                  description="Plats les plus servis, par type.")
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@ratelimit()
@cache(ttl=60 * 60)  # 1 heure : agrégat sur toutes les compositions
async def getPlatsTopTypes(request: Request) -> JSONResponse:
    """
    Retourne les plats les plus servis de chaque type.

    :return: Les plats, par type
    """
    rows = await request.app.ctx.entities.plats.getTopByType(20)
    return JSON(
        request=request,
        success=True,
        data=group_by_type(rows, lambda row: {"total": row.get("nb")}),
        status=200,
    ).generate()


# /plats/populaires
@bp.route("/populaires", methods=["GET"])
@openapi.definition(
    summary="Plats servis aujourd'hui ou cette semaine",
    description="Pour chaque type, les 10 plats canoniques servis dans le plus de restaurants aujourd'hui "
    "(`periode=jour`) ou pendant la semaine en cours, du lundi au dimanche (`periode=semaine`).",
    tag="Plats",
)
@openapi.response(status=200, content={"application/json": PlatsPopulaires},
                  description="Plats les plus servis sur la période.")
@openapi.response(status=400, content={"application/json": BadRequest}, description="Période invalide.")
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@openapi.parameter(name="periode", description="jour ou semaine (jour par défaut)", required=False, schema=str,
                   location="query", example="jour")
@ratelimit()
@inputs(
    Argument(name="periode", description="Période", methods={"periode": Rules.periode}, call=str,
             required=False, headers=False, allow_multiple=False, deprecated=False),
)
@cache(ttl=60 * 60)  # 1 heure : les menus du jour changent peu
async def getPlatsPopulaires(request: Request, periode: str | None = None) -> JSONResponse:
    """
    Retourne les plats servis dans le plus de restaurants aujourd'hui ou cette semaine.

    :param periode: jour ou semaine
    :return: La période et les plats, par type
    """
    periode = periode or "jour"
    today = datetime.now(tz=timezone("Europe/Paris")).date()
    debut, fin = (today, today) if periode == "jour" else week_bounds(today)

    rows = await request.app.ctx.entities.plats.getPopular(debut, fin, 10)
    return JSON(
        request=request,
        success=True,
        data={
            "periode": periode,
            "debut": debut.strftime("%d-%m-%Y"),
            "fin": fin.strftime("%d-%m-%Y"),
            "types": group_by_type(
                rows, lambda row: {"nb_restaurants": row.get("nb_restaurants"), "total": row.get("nb")}
            ),
        },
        status=200,
    ).generate()


# /plats/canoniques/{code}
@bp.route("/canoniques/<code>", methods=["GET"])
@openapi.definition(
    summary="Détails d'un plat canonique",
    description="Un plat canonique regroupe toutes les écritures d'un même plat "
    "(« Poulet à la basquaise », « POULET BASQUAISE (maison) »...). Son code est donné par "
    "`analyse.composants[].code` dans les menus et les plats.",
    tag="Plats",
)
@openapi.response(
    status=200,
    content={"application/json": PlatCanonique},
    description="Détails d'un plat canonique.",
)
@openapi.response(
    status=400,
    content={"application/json": BadRequest},
    description="L'ID du plat canonique doit être un nombre.",
)
@openapi.response(
    status=404,
    content={"application/json": NotFound},
    description="Le plat canonique n'existe pas.",
)
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@openapi.parameter(
    name="code",
    description="ID du plat canonique",
    required=True,
    schema=int,
    location="path",
    example=1,
)
@ratelimit()
@inputs(
    Argument(
        name="code",
        description="ID du plat canonique",
        methods={"code": Rules.integer},
        call=int,
        required=True,
        headers=False,
        allow_multiple=False,
        deprecated=False,
    )
)
@cache(ttl=300)
async def getPlatCanonique(request: Request, code: int) -> JSONResponse:
    """
    Retourne les détails d'un plat canonique.

    :param code: ID du plat canonique
    :return: Le plat canonique
    """
    canonique, libelles = await request.app.ctx.entities.plats.getCanonique(code)

    if canonique is None:
        return JSON(
            request=request,
            success=False,
            status=404,
            message="Le plat canonique n'existe pas.",
        ).generate()

    return JSON(
        request=request,
        success=True,
        data={
            "code": canonique.get("idpc"),
            "libelle": canonique.get("libelle"),
            "type": canonique.get("type_plat"),
            "vegetarien": canonique.get("vegetarien"),
            "verifie": canonique.get("source") == "humain",
            "nb_libelles": canonique.get("nb_libelles"),
            "libelles": [
                {"code": row.get("platid"), "libelle": row.get("libelle")}
                for row in libelles
            ],
        },
        status=200,
    ).generate()


# /plats/canoniques/{code}/stats
@bp.route("/canoniques/<code>/stats", methods=["GET"])
@openapi.definition(
    summary="Statistiques de service d'un plat canonique",
    description="Où et quand un plat canonique est servi : nombre de services, premier et dernier "
    "service, répartition par jour de la semaine et par repas, restaurants qui le servent le plus "
    "et prochains services déjà publiés. Un service est un couple (restaurant, date, repas).",
    tag="Plats",
)
@openapi.response(
    status=200,
    content={"application/json": PlatCanoniqueStats},
    description="Statistiques de service du plat canonique.",
)
@openapi.response(
    status=400,
    content={"application/json": BadRequest},
    description="L'ID du plat canonique doit être un nombre.",
)
@openapi.response(
    status=404,
    content={"application/json": NotFound},
    description="Le plat canonique n'existe pas.",
)
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@openapi.parameter(
    name="code",
    description="ID du plat canonique",
    required=True,
    schema=int,
    location="path",
    example=1,
)
@ratelimit()
@inputs(
    Argument(
        name="code",
        description="ID du plat canonique",
        methods={"code": Rules.integer},
        call=int,
        required=True,
        headers=False,
        allow_multiple=False,
        deprecated=False,
    )
)
@cache(ttl=60 * 60)  # 1 heure : agrégat sur toutes les compositions du plat
async def getPlatCanoniqueStats(request: Request, code: int) -> JSONResponse:
    """
    Retourne les statistiques de service d'un plat canonique.

    :param code: ID du plat canonique
    :return: Les statistiques
    """
    canonique, _ = await request.app.ctx.entities.plats.getCanonique(code, variants=0)

    if canonique is None:
        return JSON(
            request=request,
            success=False,
            status=404,
            message="Le plat canonique n'existe pas.",
        ).generate()

    today = datetime.now(tz=timezone("Europe/Paris")).date()
    stats = await request.app.ctx.entities.plats.getCanoniqueStats(code, today)

    jours = {int(k): v for k, v in json.loads(stats.get("jours") or "{}").items()}
    repas = json.loads(stats.get("repas") or "{}")

    return JSON(
        request=request,
        success=True,
        data={
            "plat": format_canonique(canonique),
            "total": stats.get("total"),
            "nb_restaurants": stats.get("nb_restaurants"),
            "premier": formatDate(stats.get("premier"), "%d-%m-%Y"),
            "dernier": formatDate(stats.get("dernier"), "%d-%m-%Y"),
            "jours": {str(day): jours.get(day, 0) for day in range(1, 8)},
            "jour_habituel": usual_day(jours),
            "repas": {tpr: repas.get(tpr, 0) for tpr in ("matin", "midi", "soir")},
            "restaurants": [
                {
                    "code": r["code"],
                    "nom": r["nom"],
                    "total": r["total"],
                    "dernier": formatIsoDate(r["dernier"]),
                }
                for r in json.loads(stats.get("top") or "[]")
            ],
            "prochains": [
                {
                    "date": formatIsoDate(p["date"]),
                    "repas": p["repas"],
                    "restaurant": {"code": p["code"], "nom": p["nom"]},
                }
                for p in json.loads(stats.get("prochains") or "[]")
            ],
        },
        status=200,
    ).generate()


# /plats/analyse
@bp.route("/analyse", methods=["POST"])
@openapi.definition(
    summary="Analyser un libellé",
    description="Analyse un libellé de plat tel qu'écrit par un restaurant : nature (plat ou "
    "information), libellé nettoyé, points, prix, allergènes déclarés, régime, et type de chaque "
    "plat qu'il contient. Un plat déjà connu prend le type enregistré dans la base (éventuellement "
    "vérifié à la main), un plat inconnu celui des règles du classifieur.",
    tag="Plats",
)
@openapi.body(
    {"application/json": AnalyseRequeteComponent},
    description="Le libellé à analyser et, si connue, la catégorie du menu.",
    required=True,
)
@openapi.response(
    status=200,
    content={"application/json": AnalysePlat},
    description="Analyse du libellé.",
)
@openapi.response(
    status=400,
    content={"application/json": BadRequest},
    description="Le corps de la requête est invalide.",
)
@openapi.response(
    status=429,
    content={"application/json": RateLimited},
    description="Vous avez envoyé trop de requêtes. Veuillez réessayer plus tard.",
)
@ratelimit()
async def postPlatAnalyse(request: Request) -> JSONResponse:
    """
    Analyse un libellé de plat.

    :return: L'analyse du libellé
    """
    try:
        body = request.json
    except Exception:
        body = None

    if not isinstance(body, dict):
        return JSON(
            request=request,
            success=False,
            status=400,
            message="Le corps de la requête doit être un objet JSON : {\"libelle\": \"...\", \"categorie\": \"...\"}.",
        ).generate()

    libelle = body.get("libelle")
    categorie = body.get("categorie")

    if not isinstance(libelle, str) or not libelle.strip() or len(libelle) > 500:
        return JSON(
            request=request,
            success=False,
            status=400,
            message="Le champ `libelle` est obligatoire (texte de 1 à 500 caractères).",
        ).generate()

    if categorie is not None and (not isinstance(categorie, str) or len(categorie) > 500):
        return JSON(
            request=request,
            success=False,
            status=400,
            message="Le champ `categorie` doit être un texte de 500 caractères maximum.",
        ).generate()

    categorie = categorie.strip() or None if categorie else None
    analyse = request.app.ctx.classifier.analyse(libelle, categorie)
    parsed = analyse.parsed

    # un plat déjà connu prend le type de la base (éventuellement vérifié à la main)
    connus = await request.app.ctx.entities.plats.getCanoniquesByKeys(
        [c.key for c in analyse.components]
    )

    composants = []
    for i, c in enumerate(analyse.components):
        connu = connus.get(c.key)
        type_defaut = connu.get("type_plat") if connu else c.type
        humain = connu is not None and connu.get("source") == "humain"

        composants.append(
            {
                "libelle": connu.get("libelle") if connu else c.label,
                "type": occurrence_type(type_defaut, categorie, main_component=i == 0),
                "type_defaut": type_defaut,
                "confiance": 1.0 if humain else round(connu.get("confiance") if connu else c.confidence, 2),
                "source": "humain" if humain else ("base" if connu else c.source),
                "connu": connu is not None,
                "code": connu.get("idpc") if connu else None,
                "vegetarien": c.vegetarian,
                "a_verifier": connu.get("a_revoir") if connu else c.needs_review,
            }
        )

    return JSON(
        request=request,
        success=True,
        data={
            "libelle": libelle,
            "nature": parsed.kind if analyse.is_dish or parsed.kind != "DISH" else "INFO",
            "type_info": parsed.info_kind,
            "libelle_net": parsed.name or None,
            "type": composants[0]["type"] if composants else None,
            "points": parsed.points,
            "prix": parsed.prices,
            "allergenes_declares": format_allergenes(parsed.allergen_ids),
            "vegetarien": analyse.vegetarian if analyse.components else parsed.vegetarian,
            "origines": parsed.origins,
            "labels": parsed.labels,
            "composants": composants,
            "version": VERSION,
        },
        status=200,
    ).generate()
