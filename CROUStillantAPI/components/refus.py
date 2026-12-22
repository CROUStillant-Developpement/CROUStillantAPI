import asyncio
import binascii
import ipaddress
import re
import time

from ..exceptions.forbidden import ForbiddenException
from dataclasses import dataclass
from sanic import Sanic, Request
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from asyncpg import Pool


# Identifiant numérique du bucket renvoyé dans X-RateLimit-Bucket pour une requête refusée
# (la colonne REQUESTS_LOGS.RATELIMIT_BUCKET est un BIGINT : une chaîne ferait échouer l'insertion du lot)
REFUSED_BUCKET = binascii.crc32(b"refused")

# Intervalle de rechargement des règles depuis la base de données (secondes)
_REFRESH_INTERVAL = 60

# Intervalle minimum entre deux logs d'erreur de chargement (secondes)
_ERROR_LOG_INTERVAL = 300

# Chemins jamais refusés :
# - /robots.txt : doit rester lisible par tous les robots
# - /v1/status : sondé par la supervision (uptime.bayfield.dev)
_EXEMPTES = frozenset({"/robots.txt", "/v1/status"})

# Previews des restaurants (/v1/restaurants/<code>/preview), jamais refusées : elles sont
# téléchargées par l'optimiseur d'images de CROUStillantWeb (User-Agent « node », IP du
# serveur) et par les robots des aperçus de liens (og:image), autorisées dans robots.txt.
_EXEMPTE_PREVIEW = re.compile(r"/v1/restaurants/[^/]+/preview/?")

# Seules les règles actives et non expirées sont chargées. Le temps restant avant expiration
# est calculé par PostgreSQL pour ne pas dépendre du fuseau horaire de la session.
_SELECT_SQL = """
    SELECT
        ID, CIBLE, HEADER_NOM, MODE, VALEUR,
        EXTRACT(EPOCH FROM (EXPIRATION - LOCALTIMESTAMP))::FLOAT AS RESTANT
    FROM REGLE_REFUS
    WHERE ACTIF
      AND (EXPIRATION IS NULL OR EXPIRATION > LOCALTIMESTAMP)
"""


def est_exempte(path: str) -> bool:
    """
    Indique si le chemin échappe aux règles de refus.

    :param path: Chemin de la requête
    :return: True si la requête ne doit jamais être refusée
    """
    return path in _EXEMPTES or _EXEMPTE_PREVIEW.fullmatch(path) is not None


@dataclass(frozen=True, slots=True)
class RegleRefus:
    """
    Règle de refus compilée, prête à être évaluée sur une requête
    """

    id: int
    cible: str
    header: str | None
    mode: str
    valeur: str
    pattern: re.Pattern | None
    reseau: ipaddress.IPv4Network | ipaddress.IPv6Network | None
    adresse: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    expire: float | None

    @classmethod
    def depuis(cls, row: dict) -> "RegleRefus":
        """
        Compile une règle depuis une ligne de la table REGLE_REFUS.

        :param row: Ligne de la base de données
        :return: La règle compilée
        :raises ValueError: Si la règle est invalide (regex, IP, CIDR)
        """
        mode = row["mode"]
        valeur = row["valeur"]

        pattern = None
        reseau = None
        adresse = None

        if mode == "REGEX":
            try:
                pattern = re.compile(valeur, re.IGNORECASE)
            except re.error as e:
                raise ValueError(f"regex invalide : {e}") from e
        elif mode == "CIDR":
            reseau = ipaddress.ip_network(valeur.strip(), strict=False)
        elif mode == "EXACT" and row["cible"] == "IP":
            # Comparaison sur l'adresse normalisée (ex : formes abrégées des IPv6)
            try:
                adresse = ipaddress.ip_address(valeur.strip())
            except ValueError:
                adresse = None

        restant = row["restant"]

        return cls(
            id=row["id"],
            cible=row["cible"],
            header=row["header_nom"].strip().lower() if row["header_nom"] else None,
            mode=mode,
            valeur=valeur.casefold(),
            pattern=pattern,
            reseau=reseau,
            adresse=adresse,
            expire=time.time() + restant if restant is not None else None,
        )

    def correspond(self, valeurs: list[str]) -> bool:
        """
        Vérifie si l'une des valeurs extraites de la requête correspond à la règle.

        :param valeurs: Valeurs de la requête pour la cible de la règle
        :return: True si la requête doit être refusée
        """
        if self.expire is not None and self.expire <= time.time():
            return False

        for valeur in valeurs:
            if self.mode == "REGEX":
                if self.pattern.search(valeur):
                    return True
            elif self.mode == "CIDR" or self.adresse is not None:
                try:
                    ip = ipaddress.ip_address(valeur.strip())
                except ValueError:
                    continue

                # IPv4 encapsulée dans une IPv6 (::ffff:a.b.c.d)
                if ip.version == 6 and ip.ipv4_mapped:
                    ip = ip.ipv4_mapped

                if self.reseau is not None and ip in self.reseau:
                    return True
                if self.adresse is not None and ip == self.adresse:
                    return True
            elif self.mode == "CONTIENT":
                if self.valeur in valeur.casefold():
                    return True
            elif valeur.strip().casefold() == self.valeur:
                return True

        return False


class Refus:
    """
    Refuse les requêtes correspondant à une règle de la table REGLE_REFUS
    (IP, plage d'IP, User-Agent, en-tête, clé d'API).

    Les règles sont gardées en mémoire et rechargées périodiquement : aucune requête
    à la base de données n'est faite pendant le traitement d'une requête. Si le
    rechargement échoue, les dernières règles chargées restent appliquées.
    """

    def __init__(self, app: Sanic) -> None:
        """
        Initialise la classe et enregistre le middleware et la tâche de rechargement

        :param app: Instance de l'application Sanic
        """
        self.regles: list[RegleRefus] = []
        self._pool: "Pool | None" = None
        self._logs = app.ctx.logs
        self._last_error_log: float = 0.0

        # Exécuté juste après le middleware qui attribue l'identifiant de la requête (priorité 999)
        @app.on_request(priority=998)
        async def verifier(request: Request):
            """
            Refuse la requête si elle correspond à une règle de refus

            :param request: Request
            """
            if not self.regles or est_exempte(request.path):
                return

            regle = self.trouver(request)
            if regle is None:
                return

            raise ForbiddenException(
                headers={
                    "X-Refus-ID": regle.id,
                    "X-Request-Refused": "true",
                    "X-RateLimit-Limit": 0,
                    "X-RateLimit-Remaining": 0,
                    "X-RateLimit-Reset": 0,
                    "X-RateLimit-Bucket": REFUSED_BUCKET,
                    "X-RateLimit-Used": 0,
                },
                extra={"refused": True, "regle": regle.id},
            )

        @app.after_server_start
        async def start_refresh_task(app: Sanic):
            """
            Charge les règles puis démarre leur rechargement périodique

            :param app: Instance de l'application Sanic
            """
            self._pool = app.ctx.pool
            await self.charger()
            app.add_task(self._refresh_loop(), name="refus_refresh")

    def trouver(self, request: Request) -> RegleRefus | None:
        """
        Cherche la première règle correspondant à la requête.

        :param request: Request
        :return: La règle correspondante, ou None
        """
        for regle in self.regles:
            if regle.correspond(self._valeurs(request, regle)):
                return regle

        return None

    @staticmethod
    def _valeurs(request: Request, regle: RegleRefus) -> list[str]:
        """
        Extrait de la requête les valeurs visées par la règle.
        Un en-tête absent vaut une chaîne vide (permet de refuser un User-Agent vide avec la regex ^$).

        :param request: Request
        :param regle: La règle évaluée
        :return: Les valeurs à comparer
        """
        if regle.cible == "IP":
            return [request.headers.get("CF-Connecting-IP", request.client_ip) or ""]
        if regle.cible == "USER_AGENT":
            return request.headers.getall("User-Agent", [""])
        if regle.cible == "API_KEY":
            return request.headers.getall("X-API-Key", [""])
        return request.headers.getall(regle.header, [""])

    async def charger(self) -> None:
        """
        Recharge les règles depuis la base de données. Les règles invalides sont ignorées
        (et signalées dans les logs) sans empêcher le chargement des autres.
        """
        if self._pool is None:
            return

        try:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(_SELECT_SQL)
        except Exception as e:
            now = time.monotonic()
            if now - self._last_error_log >= _ERROR_LOG_INTERVAL:
                self._last_error_log = now
                self._logs.warning(
                    f"Chargement des règles de refus impossible, {len(self.regles)} règle(s) conservée(s) : {e}"
                )
            return

        regles = []
        for row in rows:
            try:
                regles.append(RegleRefus.depuis(dict(row)))
            except ValueError as e:
                self._logs.warning(f"Règle de refus #{row['id']} ignorée : {e}")

        self.regles = regles

    async def _refresh_loop(self) -> None:
        """
        Tâche de fond qui recharge les règles toutes les ``_REFRESH_INTERVAL`` secondes.
        """
        while True:
            try:
                await asyncio.sleep(_REFRESH_INTERVAL)
                await self.charger()
            except asyncio.CancelledError:
                break
