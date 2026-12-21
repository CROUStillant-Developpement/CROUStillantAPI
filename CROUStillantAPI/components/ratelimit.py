import binascii
import functools
import time

from ..exceptions.ratelimit import RatelimitException
from ..exceptions.forbidden import ForbiddenException
from sanic.request import Request
from sanic.response import HTTPResponse
from asyncpg import Pool


# Identifiant numérique du bucket renvoyé dans X-RateLimit-Bucket pour une clé bannie (B_LIMIT = 0)
# (la colonne REQUESTS_LOGS.RATELIMIT_BUCKET est un BIGINT : une chaîne ferait échouer l'insertion du lot)
BANNED_BUCKET = binascii.crc32(b"banned")


class Bucket:
    """
    Classe représentant un bucket de rate limiting

    :param ident: Identifiant du bucket
    :param limit: Nombre de requêtes autorisées
    :param secs: Durée du bucket
    """

    def __init__(self, ident: str, limit: int, secs: int) -> None:
        self.ident = binascii.crc32(ident.encode())
        self.limit = limit
        self.secs = secs


class Ratelimiter:
    """
    Classe permettant de gérer les rate limits
    """

    DEFAULT = Bucket("default", 200, 60)

    def __init__(self) -> None:
        """
        Initialisation de la classe
        """
        self.ratelimits = {}
        self.last_ratelimit_cleanup = int(time.time())

        self.cache_buckets = {}
        self.cache_refresh = 300

    async def check_ratelimit(self, key: str, bucket: Bucket, error: bool = False) -> dict:
        """
        Vérifie si une requête est autorisée

        :param key: Clé de la requête
        :param bucket: Bucket de rate limiting
        :param error: Indique si une erreur est survenue lors de la récupération du bucket (ex: DB indisponible)
        :return: Headers de la requête
        """
        await self.cleanup()

        current_time = int(time.time())
        self.ratelimits.setdefault(key, {})

        window_start = current_time // bucket.secs * bucket.secs

        self.ratelimits[key].setdefault(
            bucket.ident,
            {
                "remaining": bucket.limit,
                "reset": window_start + bucket.secs,
                "window_start": window_start,
            },
        )

        bucket_data = self.ratelimits[key][bucket.ident]

        if current_time >= bucket_data["reset"]:
            bucket_data["remaining"] = bucket.limit
            bucket_data["reset"] = window_start + bucket.secs
            bucket_data["window_start"] = window_start

        bucket_data["remaining"] -= 1

        headers = {
            "X-RateLimit-Limit": bucket.limit,
            "X-RateLimit-Remaining": max(bucket_data["remaining"], 0),
            "X-RateLimit-Reset": bucket_data["reset"]
            - current_time,  # Time remaining to reset
            "X-RateLimit-Bucket": bucket.ident,
            "X-RateLimit-Used": bucket.limit - bucket_data["remaining"],
        }

        if error:
            headers["X-RateLimit-Error"] = "true"
            headers["X-RateLimit-Error-Message"] = "Ratelimit bucket check failed, default bucket applied."

        if bucket_data["remaining"] < 0:
            headers.update({"Retry-After": bucket_data["reset"] - current_time})
            raise RatelimitException(
                headers=headers, extra={"cooldown": bucket_data["reset"] - current_time}
            )

        return headers

    async def cleanup(self) -> None:
        """
        Nettoie les rate limits expirées afin de libérer de la mémoire
        """
        current_time = int(time.time())

        if current_time - self.last_ratelimit_cleanup < 60:
            return

        for key, buckets in self.ratelimits.items():
            for bucket, data in list(buckets.items()):
                if data["reset"] < current_time:
                    del self.ratelimits[key][bucket]

        self.last_ratelimit_cleanup = current_time

    async def getBucket(self, pool: Pool, key: str) -> Bucket:
        """
        Récupère un bucket, soit depuis le cache, soit depuis la base de données si le cache est expiré ou inexistant.
        Permet de limiter les requêtes à la base de données et avoir des buckets dynamiques.

        :param pool: Pool de connexions à la base de données
        :param key: Clé de la requête (IP ou API Key)
        :return: Bucket
        """
        if key in self.cache_buckets and self.cache_buckets[key]["expires"] > int(
            time.time()
        ):
            if self.cache_buckets[key]["bucket"].limit == 0:
                raise ForbiddenException(
                    headers={
                        "X-RateLimit-Limit": 0,
                        "X-RateLimit-Remaining": 0,
                        "X-RateLimit-Reset": 0,
                        "X-RateLimit-Bucket": BANNED_BUCKET,
                        "X-RateLimit-Used": 0,
                    },
                    extra={"ban": True},
                )
            else:
                return self.cache_buckets[key]["bucket"]
        else:
            async with pool.acquire() as connection:
                data = await connection.fetchrow(
                    "SELECT key, b_limit, b_secs FROM bucket WHERE key = $1", key
                )

            if data is None:
                self.cache_buckets[key] = {
                    "expires": int(time.time()) + self.cache_refresh,
                    "bucket": self.DEFAULT,
                }

                return self.DEFAULT
            else:
                if data["b_limit"] == 0:
                    self.cache_buckets[key] = {
                        "expires": int(time.time()) + self.cache_refresh,
                        "bucket": Bucket(ident="banned", limit=0, secs=0),
                    }

                    raise ForbiddenException(
                        headers={
                            "X-RateLimit-Limit": 0,
                            "X-RateLimit-Remaining": 0,
                            "X-RateLimit-Reset": 0,
                            "X-RateLimit-Bucket": BANNED_BUCKET,
                            "X-RateLimit-Used": 0,
                        },
                        extra={"ban": True},
                    )
                else:
                    bucket = Bucket(data["key"], data["b_limit"], data["b_secs"])
                    self.cache_buckets[key] = {
                        "expires": int(time.time()) + self.cache_refresh,
                        "bucket": bucket,
                    }

                    return bucket


async def checkRatelimit(
    request: Request, default_bucket: Bucket = Ratelimiter.DEFAULT
) -> dict:
    """
    Vérifie la limite de requêtes pour une requête et retourne les en-têtes X-RateLimit.

    Utilisée par le décorateur ``@ratelimit``, et directement par les routes qui ne
    retournent pas de réponse (flux ``text/event-stream``).

    :param request: Requête
    :type request: Request
    :param default_bucket: Bucket par défaut
    :type default_bucket: Bucket
    :return: Les en-têtes X-RateLimit à ajouter à la réponse
    :rtype: dict
    """
    key = request.headers.get("CF-Connecting-IP", request.client_ip)
    apikey = request.headers.get(
        "X-API-Key", None
    )  # Pour les utilisateurs qui ont une adresse IP dynamique
    if apikey:
        key = apikey

    ratelimiter: Ratelimiter = request.app.ctx.ratelimiter

    pool: Pool = getattr(request.app.ctx, "pool", None)
    error = False

    try:
        if pool:
            bucket: Bucket = await ratelimiter.getBucket(pool, key)

            # Dans certains cas comme pour les images CDN, on veut appliquer la limite la moins restrictive
            if bucket.limit < default_bucket.limit:
                bucket = default_bucket
        else:
            bucket = default_bucket
    except ForbiddenException:
        raise
    except Exception:
        # Si la récupération du bucket échoue (ex: DB indisponible), on replie sur le bucket par défaut
        # afin que les headers X-RateLimit soient toujours présents dans la réponse
        bucket = default_bucket
        error = True

    return await ratelimiter.check_ratelimit(key, bucket, error=error)


def ratelimit(default_bucket: Bucket = Ratelimiter.DEFAULT) -> callable:
    """
    Décorateur permettant de limiter le nombre de requêtes par seconde

    :param default_bucket: Bucket par défaut
    :type default_bucket: Bucket
    :return: Fonction décorée
    :rtype: callable
    """

    def wrapper(func: callable) -> callable:
        """
        Fonction interne du décorateur

        :param func: Fonction à décorer
        :type func: callable
        :return: Fonction décorée
        :rtype: callable
        """

        @functools.wraps(func)
        async def wrapped(request: Request, *args, **kwargs) -> HTTPResponse:
            """
            Fonction interne du décorateur

            :param request: Requête
            :param args: Arguments
            :param kwargs: Arguments nommés
            :return: Réponse
            """
            headers = await checkRatelimit(request, default_bucket)

            resp: HTTPResponse = await func(request, *args, **kwargs)
            resp.headers.update(headers)

            return resp

        return wrapped

    return wrapper
