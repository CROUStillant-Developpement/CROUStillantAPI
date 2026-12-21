from sanic import Sanic, Request, HTTPResponse, text
from sanic_ext import openapi
from .config import AppConfig
from .components.middleware import Middleware
from .components.ratelimit import Ratelimiter
from .components.refus import Refus
from .components.analytics import Analytics
from .components.cache import Cache
from .components.events import EventBroker
from .components.blueprint import BlueprintLoader
from .components.errors import ErrorHandler
from .entities.entities import Entities
from .utils.logger import Logger
from .utils.webhook import ErrorWebhook
from croustillant_classifier import Classifier
from dotenv import load_dotenv
from os import environ
from textwrap import dedent
from asyncpg import create_pool
from aiohttp import ClientSession
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pytz import timezone
from os import cpu_count


load_dotenv(dotenv_path=".env")


# Initialisation de l'application
app = Sanic(
    name="CROUStillantAPI",
    config=AppConfig(),
)

# Ajoute des informations à la documentation OpenAPI
app.ext.openapi.raw(
    {
        "servers": [
            {
                "url": f"{environ.get('API_DOMAIN')}",
                "description": "Serveur de production",
            }
        ],
    }
)

year = datetime.now(tz=timezone("Europe/Paris")).year

app.ext.openapi.describe(
    title=app.name,
    version=f"v{app.config.API_VERSION}",
    description=dedent(
        f"""
            # 📝 • Introduction
            ![banner](https://raw.githubusercontent.com/CROUStillant-Developpement/CROUStillantAssets/main/images/banner.png)  
            CROUStillant est un projet open-source et gratuit qui a pour but de fournir des informations sur les menus des restaurants universitaires en France et en Outre-Mer.  
            ⁣  
            L'API CROUStillant permet d'accéder à toutes les informations stockées dans la base de données du projet :  
            - Les régions où se trouvent les restaurants universitaires.  
            - Les restaurants universitaires.  
            - Les menus et plats proposés par les restaurants universitaires.  
              
            ⁣  
            💻 *Si vous souhaitez contribuer au projet, vous pouvez consulter nos dépôts sur GitHub : [github.com/CROUStillant-Developpement](https://github.com/CROUStillant-Developpement) !*  
            ⁣  
            # 🔒 • Authentification
            L'API CROUStillant ne nécessite pas d'authentification pour accéder aux données.  
            Cependant **les requêtes sont limitées à 200 par minute par adresse IP**.  
            ⁣  
            ⁣
            🏫 *Si vous êtes une organisation (université, entreprise, association, etc.), ou un particulier et que vous avez besoin de plus de requêtes, vous pouvez nous contacter à l'adresse suivante : [croustillant@bayfield.dev](mailto:croustillant@bayfield.dev) !*   
            ⁣
            # 🪪 • User-Agent
            Vous **devez obligatoirement** définir un **User-Agent personnalisé** identifiant votre application ou organisation dans vos requêtes, par exemple :  
            ```
            User-Agent: MonApplication/1.0 (contact@example.com) (+https://monapplication.com) [Affichage des menus des restaurants universitaires sur mon site web]
            ```   
            ⁣  
            Cela nous permet de vous contacter en cas de comportement anormal détecté sur votre trafic (bug, pic de requêtes, abus, etc.) avant d'envisager une limitation ou un bannissement de votre adresse IP.   
            Si vous voulez ajouter une description de votre application, vous pouvez le faire dans le User-Agent, mais **il est obligatoire d'inclure un moyen de contact** (adresse e-mail ou site web).   
            ⁣  
            ⚠️ ***Les requêtes ne comportant pas de User-Agent personnalisé (ou utilisant un User-Agent générique) pourront être limitées ou bloquées.***
               
            ⁣
            # ⚙️ • Données
            - Les données sont mises à jour plusieurs fois par jour, en fonction des changements dans les menus des restaurants universitaires.
            - Toutes les dates sont stockées en UTC+0.  
            ⁣  
            # 📄 • Termes d'utilisation
            Il y a quelques règles à respecter pour toute utilisation de l'API CROUStillant :
            - Vous ne pouvez pas utiliser l'API à des fins commerciales.
            - Vous ne pouvez pas utiliser l'API pour des activités illégales / malveillantes.
            - Vous ne devez pas abuser de l'API (limite de 200 requêtes par minute), l'utilisation de plusieurs adresses IP pour contourner cette limite est interdite.
            - Vous devez définir un User-Agent personnalisé sur toutes vos requêtes (voir la section "User-Agent" ci-dessus).
            - Vous devez créditer CROUStillant (voir la section "Crédits" ci-dessous).
               
            ⁣  
            ⚠️ ***Tout abus de l'API entraînera un bannissement temporaire ou définitif.***  
            Les requêtes ne respectant pas ces règles peuvent être refusées (erreur 403) en fonction de leur adresse IP, plage d'adresses IP, User-Agent ou en-têtes. La réponse contient alors un en-tête `X-Refus-ID` à mentionner si vous nous contactez.
               
            ⁣
            # 📑 • Crédits
            Pour toute utilisation de l'API CROUStillant ou de ses parties, merci de créditer le projet en mentionnant "CROUStillant" et en incluant un lien vers le site officiel du projet : [https://croustillant.menu](https://croustillant.menu).  
            Exemple de crédit à afficher sur un site web, une application, un projet, etc... :   
            > Données fournies par [CROUStillant.menu](https://croustillant.menu)  
            > Propulsé par [CROUStillant.menu](https://croustillant.menu)  
            > Menus fournis par [CROUStillant.menu](https://croustillant.menu)  
            > Application réalisée avec [CROUStillant.menu](https://croustillant.menu)  
            > API réalisée avec [CROUStillant.menu](https://croustillant.menu)  
            > ...
               
            ⁣  
            # 📩 • Contact
            Pour toute question, suggestion, bug, ou problème n'hésitez pas à nous contacter !  
            - E-mail : [croustillant@bayfield.dev](mailto:croustillant@bayfield.dev)  
            - GitHub : [github.com/CROUStillant-Developpement](https://github.com/CROUStillant-Developpement)  
              
            ⁣  
            ![empty](https://croustillant.menu/banner-small.png)  

            **CROUStillant Développement © 2022 - {year} | Tous droits réservés.**  
            *CROUStillant n'est pas affilié au 'CROUS' ou au 'CNOUS'.*  
        """
    ),
)

# Enregistrement du logger
app.ctx.logs = Logger("logs")

# Enregistrement du rate limiter
app.ctx.ratelimiter = Ratelimiter()

# Enregistrement des middlewares
Middleware(app)

# Enregistrement des règles de refus des requêtes (table REGLE_REFUS)
app.ctx.refus = Refus(app)

# Enregistrement du cache
app.ctx.cache = Cache(app)

# Enregistrement des statistiques d'analyse
Analytics(app)

# Enregistrement des routes
BlueprintLoader(app).register()

# Enregistrement des erreurs
ErrorHandler(app)


# Complète l'en-tête X-Robots-Tag posé par le middleware : celui-ci sort les
# endpoints déjà connus de l'index, robots.txt évite qu'ils soient explorés du
# tout. Les images de prévisualisation restent autorisées, le site s'en sert
# pour ses balises og:image.
ROBOTS_TXT = dedent(
    """\
    User-agent: *
    Allow: /v1/restaurants/*/preview
    Disallow: /v1/
    """
)


@app.route("/robots.txt", methods=["GET"], name="robots")
@openapi.no_autodoc
@openapi.exclude()
async def robots(request: Request) -> HTTPResponse:
    """
    Retourne le fichier robots.txt de l'API.

    :param request: Request
    :return: Le fichier robots.txt
    """
    return text(ROBOTS_TXT, content_type="text/plain; charset=utf-8")


@app.listener("before_server_start")
async def setup_app(app: Sanic):
    app.ctx.session = ClientSession()

    webhook_url = environ.get("ERROR_WEBHOOK_URL")
    if webhook_url:
        app.ctx.error_webhook = ErrorWebhook(app.ctx.session, webhook_url, app.ctx.logs)
        app.ctx.error_webhook_task = app.add_task(
            app.ctx.error_webhook.run_background_flush(), name="error_webhook_flush"
        )

    # Chargement de la base de données
    try:
        app.ctx.pool = await create_pool(
            database=environ["POSTGRES_DATABASE"],
            user=environ["POSTGRES_USER"],
            password=environ["POSTGRES_PASSWORD"],
            host=environ["POSTGRES_HOST"],
            port=environ["POSTGRES_PORT"],
            min_size=10,
            max_size=25,
            max_queries=50000,
            loop=app.loop,
        )
    except OSError:
        app.ctx.logs.error("Impossible de se connecter à la base de données !")
        app.ctx.logs.debug("Arrêt de l'API !")
        exit(1)

    # Crée les partitions mensuelles manquantes pour les 6 prochains mois
    async with app.ctx.pool.acquire() as conn:
        await conn.execute("SELECT maintain_requests_logs_partitions(6)")

    max_workers = (cpu_count() or 2) * 2
    app.ctx.executor = ThreadPoolExecutor(max_workers=max_workers)

    app.ctx.logs.debug(f"Utilisation de {max_workers} workers pour le ThreadPoolExecutor.")

    app.ctx.entities = Entities(app.ctx.pool)

    # Classifieur des plats (règles et tables figées, chargé une seule fois) : POST /v1/plats/analyse
    app.ctx.classifier = Classifier()

    # Diffusion des événements en temps réel (/v1/evenements)
    app.ctx.events = EventBroker(app)
    app.ctx.events.start()

    app.ctx.logs.info("API démarrée")


@app.listener("before_server_stop")
async def close_streams(app: Sanic):
    # Termine les flux d'événements en cours pour permettre un arrêt propre du serveur
    if hasattr(app.ctx, "events"):
        app.ctx.events.close()


@app.listener("after_server_stop")
async def close_app(app: Sanic):
    if hasattr(app.ctx, "error_webhook"):
        task = getattr(app.ctx, "error_webhook_task", None)
        if task and not task.done():
            task.cancel()
        await app.ctx.error_webhook.flush()

    await app.ctx.pool.close()
    await app.ctx.session.close()

    app.ctx.logs.info("API arrêtée")
