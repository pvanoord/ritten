"""Wordt door gunicorn automatisch gelezen bij het starten vanuit deze map."""
# Toegangslog zonder zoektermen: wel het pad (%(U)s), maar niet de volledige aanvraag (%(r)s), de
# querystring (%(q)s) of de verwijzende pagina (%(f)s), want daar staan gezochte adressen in.
access_log_format = '%(h)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s"'
