from sanic_ext import openapi
from ..components import (
    PlatComponent,
    PlatCanoniqueResumeComponent,
    PlatCanoniqueWithTotalComponent,
    PlatCanoniqueComponent,
    PlatCanoniqueStatsComponent,
    PlatCanoniqueRechercheComponent,
    PlatsPopulairesPeriodeComponent,
    par_type,
    AnalyseResultatComponent,
)


class Plats:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = openapi.Array(
        items=PlatCanoniqueResumeComponent,
        description="Liste des plats canoniques",
    )


class Plat:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = PlatComponent


class PlatsWithTotal:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = openapi.Array(
        items=PlatCanoniqueWithTotalComponent,
        description="Liste des plats canoniques, du plus servi au moins servi",
    )


class PlatCanonique:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = PlatCanoniqueComponent



class PlatCanoniqueStats:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = PlatCanoniqueStatsComponent


class AnalysePlat:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = AnalyseResultatComponent


class PlatsRecherche:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = openapi.Array(
        items=PlatCanoniqueRechercheComponent,
        description="Plats canoniques trouvés",
    )


class PlatsTopTypes:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = par_type(PlatCanoniqueWithTotalComponent, "Les 20 plats les plus servis, par type")


class PlatsPopulaires:
    success = openapi.Boolean(
        description="Statut de la requête",
        example=True,
    )
    data = PlatsPopulairesPeriodeComponent
