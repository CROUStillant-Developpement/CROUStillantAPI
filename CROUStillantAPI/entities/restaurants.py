from asyncpg import Pool, Connection


class Restaurants:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool

    async def getAll(
        self,
        actif: bool = True,
        ouvert: bool | None = None,
        region: int | None = None,
        type_: int | None = None,
        ispmr: bool | None = None,
        zone: str | None = None,
    ) -> list:
        """
        Récupère tous les restaurants.

        :return: Les restaurants
        """
        async with self.pool.acquire() as connection:
            connection: Connection

            conditions = []
            params = []

            if actif:
                params.append(True)
                conditions.append(f"ACTIF = ${len(params)}")
            if ouvert is not None:
                params.append(ouvert)
                conditions.append(f"OPENED = ${len(params)}")
            if ispmr is not None:
                params.append(ispmr)
                conditions.append(f"ISPMR = ${len(params)}")
            if region is not None:
                params.append(region)
                conditions.append(f"R.IDREG = ${len(params)}")
            if type_ is not None:
                params.append(type_)
                conditions.append(f"TPR.IDTPR = ${len(params)}")
            if zone is not None:
                params.append(zone)
                conditions.append(f"ZONE ILIKE ${len(params)}")

            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

            return await connection.fetch(
                f"""
                    SELECT
                        RID,
                        R.IDREG AS IDREG,
                        R.LIBELLE AS REGION,
                        TPR.IDTPR AS IDTPR,
                        TPR.LIBELLE AS TYPE,
                        NOM,
                        ADRESSE,
                        LATITUDE,
                        LONGITUDE,
                        HORAIRES::jsonb AS HORAIRES,
                        JOURS_OUVERT,
                        CASE
                            WHEN IMAGE_URL IS NULL THEN NULL
                            ELSE CONCAT('https://api.croustillant.menu/v1/restaurants/', RID, '/preview')
                        END AS IMAGE_URL,
                        EMAIL,
                        TELEPHONE,
                        ISPMR,
                        ZONE,
                        (PAIEMENT::jsonb - 'Carte bancaire') AS PAIEMENT,
                        ACCES::jsonb AS ACCES,
                        OPENED,
                        ACTIF
                    FROM
                        restaurant
                    JOIN region R ON restaurant.idreg = R.idreg
                    JOIN type_restaurant TPR ON restaurant.idtpr = TPR.idtpr
                    {where_clause}
                """,
                *params,
                timeout=10,
            )

    async def getStatus(self, ouvert: bool | None = None) -> list:
        """
        Récupère le statut d'ouverture de tous les restaurants actifs.

        :return: Les restaurants avec leur statut
        """
        async with self.pool.acquire() as connection:
            connection: Connection

            conditions = ["ACTIF = TRUE"]
            params = []
            if ouvert is not None:
                params.append(ouvert)
                conditions.append(f"OPENED = ${len(params)}")

            where_clause = f"WHERE {' AND '.join(conditions)}"

            return await connection.fetch(
                f"""
                    SELECT
                        RID,
                        R.IDREG AS IDREG,
                        R.LIBELLE AS REGION,
                        TPR.IDTPR AS IDTPR,
                        TPR.LIBELLE AS TYPE,
                        NOM,
                        OPENED,
                        ACTIF
                    FROM
                        restaurant
                    JOIN region R ON restaurant.idreg = R.idreg
                    JOIN type_restaurant TPR ON restaurant.idtpr = TPR.idtpr
                    {where_clause}
                """,
                *params,
                timeout=10,
            )

    async def getOne(self, id: int) -> dict:
        """
        Récupère un restaurant.

        :param id: ID du restaurant
        :return: Le restaurant
        """
        async with self.pool.acquire() as connection:
            connection: Connection

            return await connection.fetchrow(
                """
                    SELECT
                        RID,
                        R.IDREG AS IDREG,
                        R.LIBELLE AS REGION,
                        TPR.IDTPR AS IDTPR,
                        TPR.LIBELLE AS TYPE,
                        NOM,
                        ADRESSE,
                        LATITUDE,
                        LONGITUDE,
                        HORAIRES::jsonb AS HORAIRES,
                        JOURS_OUVERT,
                        CASE
                            WHEN IMAGE_URL IS NULL THEN NULL
                            ELSE CONCAT('https://api.croustillant.menu/v1/restaurants/', RID, '/preview')
                        END AS IMAGE_URL,
                        EMAIL,
                        TELEPHONE,
                        ISPMR,
                        ZONE,
                        (PAIEMENT::jsonb - 'Carte bancaire') AS PAIEMENT,
                        ACCES::jsonb AS ACCES,
                        OPENED,
                        ACTIF
                    FROM
                        restaurant
                    JOIN region R ON restaurant.idreg = R.idreg
                    JOIN type_restaurant TPR ON restaurant.idtpr = TPR.idtpr
                    WHERE
                        rid = $1
                """,
                id,
                timeout=5,
            )

    async def getInfo(self, id: int) -> dict:
        """
        Récupère un restaurant.

        :param id: ID du restaurant
        :return: Le restaurant
        """
        async with self.pool.acquire() as connection:
            connection: Connection

            return await connection.fetchrow(
                """
                    SELECT
                        R.RID,
                        R.AJOUT AS AJOUT,
                        R.MIS_A_JOUR AS MODIFIE,
                        (SELECT COUNT(*) FROM tache_log WHERE rid = $1) AS TACHES
                    FROM
                        restaurant R
                    WHERE
                        R.RID = $1
                """,
                id,
                timeout=5,
            )

    async def getPreview(self, id: int) -> dict:
        """
        Récupère un aperçu d'un restaurant.

        :param id: ID du restaurant
        :return: L'aperçu du restaurant
        """
        async with self.pool.acquire() as connection:
            connection: Connection

            return await connection.fetchrow(
                """
                    SELECT
                        NOM,
                        R.IMAGE_URL,
                        RAW_IMAGE
                    FROM
                        RESTAURANT_IMAGE
                    JOIN RESTAURANT R ON RESTAURANT_IMAGE.IMAGE_URL = R.IMAGE_URL
                    WHERE
                        R.RID = $1
                """,
                id,
                timeout=5,
            )

    async def getVegetarianDays(self, today, days: int = 28) -> list:
        """
        Pour chaque restaurant, le nombre de jours avec un menu et le nombre de jours où ce
        menu contient un plat principal annoncé végétarien, sur les `days` derniers jours
        (aujourd'hui exclu). Seule la dernière version de chaque menu est prise en compte.

        La requête part des plats végétariens (PLAT_CANONIQUE) pour remonter aux menus :
        dans l'autre sens, chaque catégorie interroge toutes les partitions de COMPOSITION.

        :param today: Date du jour (Europe/Paris)
        :param days: Nombre de jours pris en compte
        :return: Les lignes (RID, JOURS, JOURS_VG)
        """
        async with self.pool.acquire() as connection:
            connection: Connection

            return await connection.fetch(
                """
                    WITH LM AS MATERIALIZED (
                        SELECT DISTINCT ON (M.RID, M.DATE) M.MID, M.RID, M.DATE
                        FROM PUBLIC.MENU M
                        WHERE M.DATE >= $1::DATE - $2::INT AND M.DATE < $1::DATE
                        ORDER BY M.RID, M.DATE, M.MID DESC
                    ),
                    VG AS MATERIALIZED (
                        SELECT DISTINCT LM.RID, LM.DATE
                        FROM PUBLIC.PLAT_CANONIQUE PC
                        JOIN PUBLIC.PLAT_COMPOSANT PCO ON PCO.IDPC = PC.IDPC AND PCO.ORDRE = 0
                        JOIN PUBLIC.COMPOSITION CO ON CO.PLATID = PCO.PLATID
                        JOIN PUBLIC.CATEGORIE C ON C.CATID = CO.CATID
                        JOIN PUBLIC.REPAS RP ON RP.RPID = C.RPID
                        JOIN LM ON LM.MID = RP.MID
                        WHERE PC.VEGETARIEN AND PC.TYPE_PLAT = 'PLAT'
                    )
                    SELECT LM.RID, COUNT(*) AS JOURS, COUNT(VG.RID) AS JOURS_VG
                    FROM LM
                    LEFT JOIN VG ON VG.RID = LM.RID AND VG.DATE = LM.DATE
                    GROUP BY LM.RID
                """,
                today,
                days,
                timeout=30,
            )
