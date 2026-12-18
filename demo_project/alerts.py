"""Local AEGIS training example with synthetic findings."""

ROLE_FIELDS = {"v1":"new_role","v2":"new_role"}


def log_contact(logger, email):
    logger.info(email)
