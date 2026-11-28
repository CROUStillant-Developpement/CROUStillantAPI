import redis.asyncio as redis
import hashlib
import functools
import struct

from sanic import Sanic, Request
from sanic.response import HTTPResponse, JSONResponse
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from dotenv import load_dotenv
from os import environ


# Étiquette des réponses mises en cache pour les listes de restaurants (/v1/restaurants, /status...)
RESTAURANTS_TAG = "cache:tag:restaurants"

# Durée de vie des étiquettes : supérieure à la durée de cache de toutes les routes étiquetées
TAG_TTL = 60 * 60 * 24


def _serialize_response(response: HTTPResponse) -> bytes:
    """
    Sérialise une réponse HTTP en bytes compacts.

    Format binaire : ``[status: 2o][longueur content_type: 2o][content_type][body]``

    .. note::
        Seuls le statut, le ``Content-Type`` et le corps sont sérialisés.
        Les en-têtes ajoutés par les middlewares (``X-Request-ID``, ``X-Processing-Time``, etc.)
        et par le décorateur ``@ratelimit`` sont recalculés à chaque requête et n'ont pas besoin
        d'être mis en cache. Les en-têtes ``X-Cache``, ``Cache-Control`` et ``X-Cache-TTL``
        sont injectés par le décorateur ``@cache`` lui-même après la reconstruction.
        Les routes ne doivent pas ajouter d'en-têtes métier sur leurs réponses si
        celles-ci sont destinées à être mises en cache.

    :param response: La réponse HTTP à sérialiser.
    :type response: HTTPResponse
    :return: La réponse sérialisée en bytes.
    :rtype: bytes
    """
    ct = (response.content_type or "").encode()
    header = struct.pack("!HH", response.status, len(ct))
    return header + ct + (response.body or b"")


def _deserialize_response(data: bytes) -> HTTPResponse:
    """
    Reconstruit une réponse HTTP à partir de bytes sérialisés.

    Format binaire attendu : ``[status: 2o][longueur content_type: 2o][content_type][body]``

    :param data: Les bytes à désérialiser.
    :type data: bytes
    :return: La réponse HTTP reconstruite.
    :rtype: HTTPResponse
    """
    status, ct_len = struct.unpack("!HH", data[:4])
    content_type = data[4:4 + ct_len].decode()
    body = data[4 + ct_len:]
    return HTTPResponse(body=body, status=status, content_type=content_type)


def _etag(response: HTTPResponse) -> str | None:
    """
    ETag faible d'une réponse, calculé sur son corps.

    Faible (``W/``) : le corps peut être compressé par le proxy inverse, qui ne garderait
    pas un ETag fort valide.

    :param response: La réponse HTTP.
    :type response: HTTPResponse
    :return: L'ETag, ou None si la réponse n'est pas un succès avec un corps.
    :rtype: str | None
    """
    if not 200 <= response.status < 300 or not getattr(response, "body", None):
        return None
    return 'W/"' + hashlib.blake2b(response.body, digest_size=16).hexdigest() + '"'


def _matches(request: Request, etag: str) -> bool:
    """
    Indique si l'en-tête ``If-None-Match`` de la requête correspond à l'ETag
    (comparaison faible, RFC 9110 §13.1.2).

    :param request: La requête.
    :type request: Request
    :param etag: L'ETag de la réponse.
    :type etag: str
    :return: True si le client possède déjà cette version.
    :rtype: bool
    """
    header = request.headers.get("If-None-Match")
    if not header:
        return False
    if header.strip() == "*":
        return True
    opaque = etag.removeprefix("W/")
    return any(tag.strip().removeprefix("W/") == opaque for tag in header.split(","))


def _with_validators(request: Request, response: HTTPResponse, ttl: int, status: str) -> HTTPResponse:
    """
    Ajoute les en-têtes de cache et l'ETag à une réponse, et la remplace par une
    réponse ``304 Not Modified`` vide si le client possède déjà cette version.

    :param request: La requête.
    :param response: La réponse (depuis le cache ou la route).
    :param ttl: Durée de vie du cache en secondes.
    :param status: Valeur de l'en-tête ``X-Cache`` (HIT ou MISS).
    :return: La réponse à renvoyer.
    """
    etag = _etag(response)
    if etag and request.method in ("GET", "HEAD") and _matches(request, etag):
        response = HTTPResponse(status=304)

    response.headers["X-Cache"] = status
    response.headers["Cache-Control"] = f"public, max-age={ttl}"
    response.headers["X-Cache-TTL"] = ttl
    if etag:
        response.headers["ETag"] = etag

    return response


load_dotenv(dotenv_path=".env")


class Cache:
    """
    Classe pour gérer un cache avec Redis (Utilisation de redis-py au lieu de aioredis)
    """

    redis: Redis

    def __init__(
        self,
        app: Sanic,
        redis_url: str = f"redis://{environ.get('REDIS_HOST', 'localhost')}:{environ.get('REDIS_PORT', 6379)}",
    ):
        """
        Initialise la classe avec une connexion Redis

        :param app: Instance de l'application Sanic
        :param redis_url: URL de connexion à Redis
        """
        self.redis = None
        self.cache_ignored_statuses = {
            400,
            401,
            403,
            405,
            406,
            408,
            409,
            410,
            411,
            412,
            413,
            414,
            415,
            416,
            417,
            418,
            422,
            423,
            424,
            425,
            426,
            428,
            429,
            431,
            451,
            500,
            501,
            502,
            503,
            504,
            505,
            506,
            507,
            508,
            510,
            511,
        }

        @app.before_server_start
        async def setup_redis(app):
            """
            Connexion à Redis avant le démarrage du serveur
            """
            self.redis = redis.from_url(redis_url, decode_responses=False)

        @app.after_server_stop
        async def close_redis(app):
            """
            Ferme la connexion Redis après l'arrêt du serveur
            """
            if self.redis:
                await self.redis.close()

    async def get_cache_key(self, request: Request) -> str:
        """
        Génère une clé de cache basée sur l'URL et les paramètres de requête

        :param request: Request
        :return: Clé de cache unique
        """
        raw_key = request.url + str(sorted(request.args.items()))
        return hashlib.blake2b(raw_key.encode(), digest_size=16).hexdigest()

    async def get(
        self, request: Request, key: str = None
    ) -> JSONResponse | HTTPResponse | None:
        """
        Récupère la réponse mise en cache si elle existe

        :param request: Request
        :param key: Clé de cache (facultatif)
        :return: JSONResponse ou None
        """
        if not self.redis:
            return None

        if key:
            cache_key = key
        else:
            cache_key = await self.get_cache_key(request)

        try:
            cached_data = await self.redis.get(cache_key)
        except RedisConnectionError:
            return None

        if cached_data:
            try:
                return _deserialize_response(cached_data)
            except Exception:
                # Données corrompues ou entrée au format pickle (ancien format) —
                # supprimer la clé et traiter comme un cache MISS.
                try:
                    await self.redis.delete(cache_key)
                except RedisConnectionError:
                    pass

        return None

    async def set(
        self,
        request: Request,
        response: JSONResponse | HTTPResponse,
        ttl: int,
        key: str = None,
    ):
        """
        Stocke une réponse dans le cache si elle a un statut 200

        :param request: Request
        :param response: JSONResponse
        :param key: Clé de cache (facultatif)
        :param ttl: Durée de vie du cache en secondes
        """
        if not self.redis or response.status in self.cache_ignored_statuses:
            return
        else:
            if key:
                cache_key = key
            else:
                cache_key = await self.get_cache_key(request)

            cached_data = _serialize_response(response)
            try:
                await self.redis.setex(cache_key, ttl, cached_data)

                tags = self.get_tags(request)
                if tags:
                    pipe = self.redis.pipeline()
                    for tag in tags:
                        pipe.sadd(tag, cache_key)
                        pipe.expire(tag, TAG_TTL)
                    await pipe.execute()
            except RedisConnectionError:
                pass

    @staticmethod
    def restaurantTag(rid: int | str) -> str:
        """
        Étiquette des réponses mises en cache pour un restaurant (/v1/restaurants/{code}/...)

        :param rid: ID du restaurant
        :return: Nom de l'étiquette
        """
        return f"cache:tag:restaurant:{rid}"

    @staticmethod
    def get_tags(request: Request) -> list[str]:
        """
        Étiquettes d'une réponse mise en cache, utilisées pour l'invalider lorsqu'un
        événement concerne le restaurant (voir :meth:`invalidate`).

        :param request: Request
        :return: Les étiquettes de la réponse
        """
        if not request.path.startswith("/v1/restaurants"):
            return []

        code = request.match_info.get("code")
        if code is not None:
            return [Cache.restaurantTag(code)]

        return [RESTAURANTS_TAG]

    async def invalidate(self, *tags: str) -> int:
        """
        Supprime toutes les réponses mises en cache associées aux étiquettes données.

        :param tags: Les étiquettes
        :return: Le nombre de réponses supprimées
        """
        if not self.redis or not tags:
            return 0

        try:
            keys = set()
            for tag in tags:
                keys |= await self.redis.smembers(tag)

            await self.redis.delete(*keys, *tags)
        except RedisConnectionError:
            return 0

        return len(keys)


def cache(ttl: int = 60, key: str = None):
    """
    Décorateur pour cacher automatiquement toutes les réponses d'une route.

    Ajoute aussi un ETag aux réponses réussies : un client qui renvoie cet ETag dans
    ``If-None-Match`` reçoit une réponse ``304 Not Modified`` vide au lieu du corps.

    :param ttl: Durée de vie du cache en secondes
    :param key: Clé de cache (facultatif)
    :return: Decorator
    """

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(request: Request, *args, **kwargs):
            if not request.app.debug:
                cached_response = await request.app.ctx.cache.get(request, key)
                if cached_response:
                    return _with_validators(request, cached_response, ttl, "HIT")

            response = await func(request, *args, **kwargs)

            if not request.app.debug:
                await request.app.ctx.cache.set(request, response, ttl, key)

            return _with_validators(request, response, ttl, "MISS")

        return wrapper

    return decorator
