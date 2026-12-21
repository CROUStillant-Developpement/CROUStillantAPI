from sanic.exceptions import SanicException


class ForbiddenException(SanicException):
    status_code = 403
    quiet = True

    @property
    def message(self):
        extra = self.extra or {}

        if extra.get("refused"):
            return f"Votre requête a été refusée car elle ne respecte pas les conditions d'utilisation de l'API. Si vous pensez qu'il s'agit d'une erreur, veuillez nous contacter à l'adresse suivante en indiquant la référence {extra.get('regle')} (en-tête X-Refus-ID) : croustillant@bayfield.dev."
        elif extra.get("ban"):
            return "Vous avez été banni du service pour non-respect des règles d'utilisation. Si vous pensez qu'il s'agit d'une erreur, veuillez nous contacter à l'adresse suivante : croustillant@bayfield.dev."
        else:
            return "Vous n'avez pas les permissions nécessaires pour accéder à cette ressource. Si vous pensez qu'il s'agit d'une erreur, veuillez nous contacter à l'adresse suivante : croustillant@bayfield.dev."
