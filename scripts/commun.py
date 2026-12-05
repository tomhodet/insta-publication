#!/usr/bin/env python3
"""Fonctions communes aux scripts du dépôt de publication.

Bibliothèque standard uniquement : rien à installer sur le runner GitHub.

Règle de sécurité : aucun secret n'est écrit, affiché ou journalisé.
Tout texte qui sort de ce module (console, journal, ticket) passe par masquer().
"""

import glob
import http.client
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
AGENT = "insta-publication/1.0"

# Relances d'un appel en erreur passagère (secondes entre deux essais).
DELAIS_RELANCE = (10, 30, 60, 120, 240)
DELAIS_ACCESSOIRE = (10, 30, 60)
# Erreurs de l'API Instagram considérées comme passagères.
CODES_PASSAGERS = {-1, 1, 2}
SOUS_CODES_PASSAGERS = {2207032, 2207001}
# Limites de débit : inutile d'insister pendant le même passage.
CODES_LIMITE = {4, 17, 32, 613}
SOUS_CODES_LIMITE = {2207042}

JOURNAL_MAX = 200
MOTIF_SLUG = re.compile(r"^_?[a-z0-9]+(?:-[a-z0-9]+)*$")
MOTIF_SECRET = re.compile(r"^IG_TOKEN_[A-Z0-9_]+$")
MOTIF_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MOTIF_HEURE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

CLIENT_DEFAUT = {
    "actif": False,
    "fuseau": "Europe/Paris",
    "heure_defaut": "17:30",
    "plage_publication": ["07:00", "21:30"],
    "rattrapage_heures": 20,
    "location_id": "",
    "story_auto": False,
    "alt_text": True,
}
CONFIG_DEFAUT = {
    "mention": "tomhodet",
    "api_base": "https://graph.instagram.com",
    "depot": "tomhodet/insta-publication",
    "branche": "main",
}


# ---------------------------------------------------------------- erreurs

class ErreurDonnees(Exception):
    """Fichier du dépôt absent, illisible ou incohérent."""


class ErreurGit(Exception):
    """Commande git en échec."""


class ErreurAPI(Exception):
    """Erreur renvoyée par une API (ou absence de réponse)."""

    def __init__(self, message, http=0, code=None, sous_code=None,
                 transitoire=False, reseau=False, etape="", detail=""):
        super().__init__(message)
        self.message = str(message or "")
        self.http = int(http or 0)
        self.code = code
        self.sous_code = sous_code
        self.transitoire = bool(transitoire)
        self.reseau = bool(reseau)
        self.etape = etape
        self.detail = str(detail or "")
        self.essais = 1

    @property
    def jeton_refuse(self):
        return self.code == 190

    @property
    def limite(self):
        return (self.http == 429 or self.code in CODES_LIMITE
                or self.sous_code in SOUS_CODES_LIMITE)

    @property
    def passagere(self):
        if self.jeton_refuse or self.limite:
            return False
        return (self.reseau or self.http >= 500 or self.transitoire
                or self.code in CODES_PASSAGERS
                or self.sous_code in SOUS_CODES_PASSAGERS)

    def __str__(self):
        morceaux = []
        if self.reseau:
            morceaux.append("pas de réponse")
        if self.http:
            morceaux.append("HTTP %d" % self.http)
        if self.code is not None:
            morceaux.append("code %s" % self.code)
        if self.sous_code is not None:
            morceaux.append("sous-code %s" % self.sous_code)
        texte = ", ".join(morceaux)
        message = self.message
        if self.detail and self.detail not in message:
            message = (message + " (" + self.detail + ")").strip()
        if message:
            texte = (texte + " : " if texte else "") + message
        if self.etape:
            texte = self.etape + " : " + texte
        return masquer(texte)[:600]


# ---------------------------------------------------------------- secrets et masquage

_SECRETS_CONNUS = set()
_MOTIFS_SECRETS = [
    (re.compile(r"(access_token|client_secret|input_token|fb_exchange_token|refresh_token)=[^&\s\"'<>]+",
                re.I), r"\1=***"),
    (re.compile(r"(Bearer)\s+[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1 ***"),
    (re.compile(r"://[^/@\s]+@"), "://***@"),
    (re.compile(r"\b(IG[A-Za-z0-9_-]{30,}|EAA[A-Za-z0-9]{30,}|gh[pousr]_[A-Za-z0-9]{20,}"
                r"|github_pat_[A-Za-z0-9_]{20,})"), "***"),
]


def declarer_secret(valeur):
    """Enregistre une valeur à ne jamais laisser sortir."""
    if isinstance(valeur, str):
        for v in (valeur, valeur.strip()):
            if len(v) >= 6:
                _SECRETS_CONNUS.add(v)


def masquer(texte):
    """Retire tout secret connu ou reconnaissable d'un texte."""
    t = str(texte)
    for secret in sorted(_SECRETS_CONNUS, key=len, reverse=True):
        t = t.replace(secret, "***")
    for motif, remplacement in _MOTIFS_SECRETS:
        t = motif.sub(remplacement, t)
    return t


def charger_secrets():
    """Lit SECRETS_JSON (toJSON(secrets) du workflow). Noms en majuscules."""
    brut = os.environ.get("SECRETS_JSON", "")
    donnees = {}
    if brut.strip():
        try:
            donnees = json.loads(brut)
        except ValueError:
            avertir("SECRETS_JSON est illisible : aucun secret chargé.")
            donnees = {}
    if not isinstance(donnees, dict):
        donnees = {}
    secrets = {}
    for nom, valeur in donnees.items():
        if isinstance(valeur, str) and valeur.strip():
            declarer_secret(valeur)
            secrets[str(nom).upper()] = valeur.strip()
    for nom in ("GITHUB_TOKEN", "GH_TOKEN", "PEXELS_API_KEY"):
        declarer_secret(os.environ.get(nom, ""))
    return secrets


# ---------------------------------------------------------------- sortie console

def _une_ligne(texte):
    return re.sub(r"\s*[\r\n]+\s*", " ", masquer(texte)).strip()


def dire(message):
    ligne = _une_ligne(message)
    if ligne.startswith("::"):
        ligne = " " + ligne
    print(ligne, flush=True)


def _annotation(genre, message):
    ligne = _une_ligne(message)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        ligne = ligne.replace("%", "%25")
        print("::%s::%s" % (genre, ligne), flush=True)
    else:
        prefixe = "AVERTISSEMENT" if genre == "warning" else "ERREUR"
        print("%s : %s" % (prefixe, ligne), flush=True)


def avertir(message):
    _annotation("warning", message)


def signaler_erreur(message):
    _annotation("error", message)


def signaler_imprevu(ou, erreur):
    """Erreur que le code n'attendait pas : type, message et trace, toujours masqués."""
    import traceback
    signaler_erreur("%s : erreur imprévue (%s : %s)" % (ou, type(erreur).__name__, erreur))
    for ligne in masquer("".join(traceback.format_exception(type(erreur), erreur, erreur.__traceback__))).splitlines():
        print("    " + ligne, flush=True)


def resumer(ligne):
    """Ajoute une ligne au résumé du passage (onglet Actions), sans secret."""
    chemin = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not chemin:
        return
    try:
        with open(chemin, "a", encoding="utf-8") as f:
            f.write(masquer(ligne).rstrip() + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- temps

class Temps:
    """Horloge et attente. Remplaçable dans les tests pour ne jamais dormir."""

    def __init__(self, maintenant=None):
        self._decalage = timedelta(0)
        if maintenant is not None:
            self._decalage = maintenant - datetime.now(UTC)

    def maintenant(self):
        return datetime.now(UTC) + self._decalage

    def attendre(self, secondes):
        if secondes > 0:
            time.sleep(secondes)


def lire_instant(texte):
    """Lit une date ISO 8601. Sans fuseau, l'heure est comprise en UTC."""
    t = str(texte).strip().replace("Z", "+00:00")
    try:
        instant = datetime.fromisoformat(t)
    except ValueError as e:
        raise ErreurDonnees("instant illisible : %s" % texte) from e
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant.astimezone(UTC)


def iso(instant):
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def heure_locale(instant, fuseau):
    """Texte lisible dans le fuseau du client : 2027-01-05 à 17:30."""
    if isinstance(instant, str):
        instant = lire_instant(instant)
    return instant.astimezone(ZoneInfo(fuseau)).strftime("%Y-%m-%d à %H:%M")


# ---------------------------------------------------------------- fichiers

def racine_depot():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def lire_json(chemin, defaut=None):
    """Lit un fichier JSON. Absent : renvoie defaut. Illisible : ErreurDonnees."""
    if not os.path.exists(chemin):
        return defaut
    try:
        with open(chemin, "r", encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError) as e:
        raise ErreurDonnees("fichier illisible : %s (%s)" % (os.path.basename(chemin), type(e).__name__)) from e


def ecrire_json(chemin, donnees):
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    texte = json.dumps(donnees, ensure_ascii=False, indent=2) + "\n"
    texte = masquer(texte)
    provisoire = chemin + ".tmp"
    with open(provisoire, "w", encoding="utf-8") as f:
        f.write(texte)
    os.replace(provisoire, chemin)


def charger_config(racine):
    config = dict(CONFIG_DEFAUT)
    lu = lire_json(os.path.join(racine, "config.json"), {})
    if isinstance(lu, dict):
        config.update({k: v for k, v in lu.items() if v not in (None, "")})
    mention = str(config.get("mention", "")).lstrip("@")
    if not re.match(r"^[A-Za-z0-9-]{1,39}$", mention):
        mention = CONFIG_DEFAUT["mention"]
    config["mention"] = mention
    config["api_base"] = (os.environ.get("API_BASE") or config["api_base"]).rstrip("/")
    return config


# ---------------------------------------------------------------- clients et calendriers

def est_exemple(slug):
    """Un dossier qui commence par un tiret bas est un modèle : il ne publie jamais."""
    return slug.startswith("_")


def lister_slugs(racine):
    slugs = []
    for chemin in sorted(glob.glob(os.path.join(racine, "clients", "*", "client.json"))):
        slugs.append(os.path.basename(os.path.dirname(chemin)))
    return slugs


def dossier_client(racine, slug):
    return os.path.join(racine, "clients", slug)


def chemin_etat(racine, slug, nom):
    return os.path.join(racine, "clients", slug, "etat", nom)


def nom_secret_defaut(slug):
    return "IG_TOKEN_" + re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")


def charger_client(racine, slug):
    if not MOTIF_SLUG.match(slug):
        raise ErreurDonnees("nom de dossier client invalide : %s" % slug)
    lu = lire_json(os.path.join(dossier_client(racine, slug), "client.json"))
    if not isinstance(lu, dict):
        raise ErreurDonnees("client.json absent ou invalide pour %s" % slug)
    client = dict(CLIENT_DEFAUT)
    client.update(lu)
    client["slug"] = slug
    client.setdefault("nom", slug)
    client["actif"] = client.get("actif") is True
    client["ig_user_id"] = str(client.get("ig_user_id", "")).strip()
    secret = str(client.get("secret_jeton") or nom_secret_defaut(slug)).strip()
    if not MOTIF_SECRET.match(secret):
        raise ErreurDonnees("secret_jeton invalide dans client.json de %s" % slug)
    client["secret_jeton"] = secret
    try:
        ZoneInfo(str(client["fuseau"]))
    except Exception as e:
        raise ErreurDonnees("fuseau inconnu pour %s : %s" % (slug, client["fuseau"])) from e
    if not MOTIF_HEURE.match(str(client["heure_defaut"])):
        raise ErreurDonnees("heure_defaut invalide pour %s" % slug)
    plage = client["plage_publication"]
    if (not isinstance(plage, list) or len(plage) != 2
            or not all(MOTIF_HEURE.match(str(h)) for h in plage)):
        raise ErreurDonnees("plage_publication invalide pour %s" % slug)
    try:
        client["rattrapage_heures"] = float(client["rattrapage_heures"])
    except (TypeError, ValueError) as e:
        raise ErreurDonnees("rattrapage_heures invalide pour %s" % slug) from e
    if not client["ig_user_id"].isdigit():
        raise ErreurDonnees("ig_user_id invalide pour %s" % slug)
    client["location_id"] = str(client.get("location_id") or "").strip()
    return client


def charger_calendrier(racine, slug):
    lu = lire_json(os.path.join(dossier_client(racine, slug), "calendrier.json"), [])
    if not isinstance(lu, list):
        raise ErreurDonnees("calendrier.json de %s : une liste est attendue" % slug)
    posts = []
    for post in lu:
        if not isinstance(post, dict) or not MOTIF_DATE.match(str(post.get("date", ""))):
            raise ErreurDonnees("calendrier.json de %s : entrée sans date valide" % slug)
        posts.append(post)
    posts.sort(key=lambda p: p["date"])
    return posts


def charger_publies(racine, slug):
    lu = lire_json(chemin_etat(racine, slug, "publies.json"), [])
    if not isinstance(lu, list) or not all(isinstance(p, dict) for p in lu):
        raise ErreurDonnees("etat/publies.json de %s : une liste est attendue" % slug)
    return lu


def debut_legende(texte):
    """Les 80 premiers caractères d'une légende, espaces normalisés (anti-doublon)."""
    return re.sub(r"\s+", " ", str(texte or "")).strip()[:80]


def deja_paru(post, publies):
    """Anti-doublon par l'état : même date, ou même début de légende."""
    debut = debut_legende(post.get("legende"))
    for paru in publies:
        if paru.get("date") == post.get("date"):
            return True
        if debut and paru.get("debut_legende") == debut:
            return True
    return False


def heure_du_post(post, client):
    heure = str(post.get("heure") or client["heure_defaut"])
    if not MOTIF_HEURE.match(heure):
        heure = client["heure_defaut"]
    return heure


def echeance(post, client):
    """Instant (UTC) où le post doit paraître : date + heure dans le fuseau du client."""
    annee, mois, jour = (int(x) for x in post["date"].split("-"))
    h, m = (int(x) for x in heure_du_post(post, client).split(":"))
    local = datetime(annee, mois, jour, h, m, tzinfo=ZoneInfo(client["fuseau"]))
    return local.astimezone(UTC)


def dans_plage(instant, client):
    """Vrai si l'heure locale de l'instant est dans plage_publication."""
    local = instant.astimezone(ZoneInfo(client["fuseau"]))
    minute = local.hour * 60 + local.minute
    debut, fin = (int(x[:2]) * 60 + int(x[3:]) for x in client["plage_publication"])
    if debut <= fin:
        return debut <= minute <= fin
    return minute >= debut or minute <= fin


def nombre_images(post):
    if post.get("type") == "carrousel":
        return len(post.get("images") or [])
    return 1


# ---------------------------------------------------------------- journal

class Journal:
    """Journal d'un client : etat/journal.json, 200 derniers événements, sans secret."""

    def __init__(self, racine, slug, temps):
        self.chemin = chemin_etat(racine, slug, "journal.json")
        self.slug = slug
        self.temps = temps
        self.nouveaux = []

    def noter(self, niveau, evenement, message, **plus):
        entree = {"quand": iso(self.temps.maintenant()), "niveau": niveau,
                  "evenement": evenement, "message": masquer(message)[:800]}
        for cle, valeur in plus.items():
            if valeur not in (None, ""):
                entree[cle] = masquer(valeur) if isinstance(valeur, str) else valeur
        self.nouveaux.append(entree)
        texte = "[%s] %s : %s" % (self.slug, evenement, message)
        if niveau == "erreur":
            signaler_erreur(texte)
        elif niveau == "avertissement":
            avertir(texte)
        else:
            dire(texte)

    def enregistrer(self):
        """Écrit les nouveaux événements. Renvoie le chemin si le fichier a changé."""
        if not self.nouveaux:
            return None
        try:
            existant = lire_json(self.chemin, [])
        except ErreurDonnees:
            existant = []
        if not isinstance(existant, list):
            existant = []
        ecrire_json(self.chemin, (existant + self.nouveaux)[-JOURNAL_MAX:])
        self.nouveaux = []
        return self.chemin


# ---------------------------------------------------------------- HTTP

class _SansRedirection(urllib.request.HTTPRedirectHandler):
    """Ne suit aucune redirection : un jeton ne doit pas partir vers un autre hôte."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OUVREUR = urllib.request.build_opener(_SansRedirection)


def requete_http(methode, url, entetes=None, corps=None, delai=60):
    """Renvoie (statut, texte, entêtes en minuscules). Lève ErreurAPI(reseau) sans réponse."""
    entetes = dict(entetes or {})
    entetes.setdefault("User-Agent", AGENT)
    entetes.setdefault("Accept", "application/json")
    donnees = None
    if corps is not None:
        donnees = json.dumps(corps, ensure_ascii=False).encode("utf-8")
        entetes["Content-Type"] = "application/json"
    requete = urllib.request.Request(url, data=donnees, method=methode, headers=entetes)
    try:
        with _OUVREUR.open(requete, timeout=delai) as reponse:
            texte = reponse.read().decode("utf-8", "replace")
            return reponse.status, texte, {k.lower(): v for k, v in reponse.headers.items()}
    except urllib.error.HTTPError as e:
        try:
            texte = e.read().decode("utf-8", "replace")
        except Exception:
            texte = ""
        entetes_rep = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        return e.code, texte, entetes_rep
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
            http.client.HTTPException, OSError) as e:
        raison = getattr(e, "reason", None) or e
        raise ErreurAPI("%s (%s)" % (type(e).__name__, masquer(raison)), reseau=True) from None


def analyser_reponse_graph(statut, texte, etape=""):
    """Renvoie le JSON d'une réponse réussie, sinon lève ErreurAPI."""
    try:
        donnees = json.loads(texte) if texte.strip() else {}
    except ValueError:
        donnees = None
    if 200 <= statut < 300 and isinstance(donnees, dict) and "error" not in donnees:
        return donnees
    erreur = donnees.get("error") if isinstance(donnees, dict) else None
    if isinstance(erreur, dict):
        raise ErreurAPI(erreur.get("message", ""), http=statut, code=erreur.get("code"),
                        sous_code=erreur.get("error_subcode"),
                        transitoire=erreur.get("is_transient") is True, etape=etape,
                        detail=erreur.get("error_user_msg") or erreur.get("error_user_title") or "")
    raise ErreurAPI("réponse inattendue : %s" % masquer(texte)[:200], http=statut, etape=etape)


# ---------------------------------------------------------------- API Instagram

class Instagram:
    """Appels à l'API Instagram (Instagram API with Instagram Login).

    Le jeton part en en-tête Authorization: Bearer, jamais dans une adresse,
    sauf pour le renouvellement où l'API l'exige en paramètre.
    """

    def __init__(self, api_base, ig_user_id, jeton, temps, noter=None, limite=None):
        self.api = api_base.rstrip("/")
        self.ig = str(ig_user_id)
        self.jeton = jeton
        self.temps = temps
        self.noter = noter or (lambda message: None)
        self.limite = limite  # instant après lequel on ne relance plus
        self.delais = DELAIS_RELANCE
        self.relances = 0
        declarer_secret(jeton)

    def _une_fois(self, methode, chemin, params, corps, etape, jeton_en_parametre=False):
        url = self.api + chemin
        entetes = {}
        params = dict(params or {})
        if jeton_en_parametre:
            params["access_token"] = self.jeton
        else:
            entetes["Authorization"] = "Bearer " + self.jeton
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            statut, texte, _ = requete_http(methode, url, entetes, corps)
        except ErreurAPI as e:
            e.etape = etape
            raise
        return analyser_reponse_graph(statut, texte, etape)

    def appel(self, methode, chemin, params=None, corps=None, etape="", delais=None,
              avant_relance=None, jeton_en_parametre=False):
        """Un appel avec relances espacées sur erreur passagère.

        avant_relance : fonction appelée avant chaque nouvel essai ; si elle renvoie
        autre chose que None, cette valeur est le résultat (l'action avait abouti).
        """
        delais = self.delais if delais is None else delais
        essai = 0
        while True:
            try:
                return self._une_fois(methode, chemin, params, corps, etape, jeton_en_parametre)
            except ErreurAPI as e:
                e.essais = essai + 1
                if not e.passagere or essai >= len(delais):
                    raise
                pause = delais[essai]
                if self.limite and self.temps.maintenant() + timedelta(seconds=pause) > self.limite:
                    raise
                self.noter("erreur passagère (%s), nouvel essai dans %d s" % (e, pause))
                self.relances += 1
                self.temps.attendre(pause)
                essai += 1
                if avant_relance is not None:
                    deja = avant_relance()
                    if deja is not None:
                        return deja

    def moi(self):
        return self.appel("GET", "/me", params={"fields": "user_id,username"},
                          etape="vérification du jeton")

    def derniers_posts(self, nombre=10, delais=None):
        rep = self.appel("GET", "/%s/media" % self.ig,
                         params={"fields": "caption,timestamp", "limit": str(nombre)},
                         etape="lecture des derniers posts", delais=delais)
        liste = rep.get("data")
        return liste if isinstance(liste, list) else []

    def creer_conteneur(self, champs, etape="création du conteneur"):
        rep = self.appel("POST", "/%s/media" % self.ig, corps=champs, etape=etape)
        identifiant = str(rep.get("id") or "")
        if not identifiant:
            raise ErreurAPI("réponse sans identifiant de conteneur", etape=etape)
        return identifiant

    def attendre_pret(self, conteneur, etape="préparation du conteneur", maximum=300, pas=5):
        """Attend le statut FINISHED. ERROR, EXPIRED ou délai dépassé : ErreurAPI."""
        ecoule = 0
        self.temps.attendre(2)
        while True:
            rep = self.appel("GET", "/%s" % conteneur, params={"fields": "status_code"}, etape=etape)
            statut = str(rep.get("status_code") or "")
            if statut == "FINISHED":
                return
            if statut in ("ERROR", "EXPIRED", "PUBLISHED"):
                raise ErreurAPI("conteneur en statut %s" % statut, etape=etape)
            if ecoule >= maximum:
                raise ErreurAPI("conteneur toujours en statut %s après %d s" % (statut or "inconnu", ecoule),
                                etape=etape)
            self.temps.attendre(pas)
            ecoule += pas

    def publier(self, conteneur, avant_relance=None, etape="publication"):
        rep = self.appel("POST", "/%s/media_publish" % self.ig, corps={"creation_id": conteneur},
                         etape=etape, avant_relance=avant_relance)
        if isinstance(rep, dict):
            identifiant = str(rep.get("id") or "")
        else:
            identifiant = str(rep or "")
        if not identifiant:
            raise ErreurAPI("réponse sans identifiant de publication", etape=etape)
        return identifiant

    def commenter(self, media, message):
        rep = self.appel("POST", "/%s/comments" % media, corps={"message": message},
                         etape="premier commentaire", delais=DELAIS_ACCESSOIRE)
        return str(rep.get("id") or "")

    def renouveler(self):
        """Renvoie (nouveau jeton, durée de validité en secondes)."""
        rep = self.appel("GET", "/refresh_access_token", params={"grant_type": "ig_refresh_token"},
                         etape="renouvellement du jeton", delais=DELAIS_ACCESSOIRE,
                         jeton_en_parametre=True)
        nouveau = str(rep.get("access_token") or "")
        declarer_secret(nouveau)
        if not nouveau:
            raise ErreurAPI("réponse sans jeton", etape="renouvellement du jeton")
        try:
            duree = int(rep.get("expires_in") or 0)
        except (TypeError, ValueError):
            duree = 0
        return nouveau, duree


# ---------------------------------------------------------------- tickets GitHub

class Tickets:
    """Tickets (issues) du dépôt : un seul ticket ouvert par incident, trouvé par son titre.

    Rien ici n'est bloquant : une erreur de l'API GitHub est notée et le passage continue.
    """

    def __init__(self, config, actif=True):
        self.api = (os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
        self.depot = os.environ.get("GITHUB_REPOSITORY", "")
        self.jeton = os.environ.get("GITHUB_TOKEN", "")
        self.mention = config.get("mention", CONFIG_DEFAUT["mention"])
        self.disponible = bool(actif and self.depot and self.jeton)
        declarer_secret(self.jeton)

    def _appel(self, methode, chemin, corps=None):
        url = "%s/repos/%s%s" % (self.api, self.depot, chemin)
        entetes = {"Authorization": "Bearer " + self.jeton,
                   "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        statut, texte, _ = requete_http(methode, url, entetes, corps, delai=30)
        if not 200 <= statut < 300:
            raise ErreurAPI("API GitHub : %s" % masquer(texte)[:200], http=statut)
        try:
            return json.loads(texte) if texte.strip() else {}
        except ValueError:
            return {}

    def _ouverts(self):
        tickets = []
        for page in range(1, 6):
            lot = self._appel("GET", "/issues?state=open&per_page=100&page=%d" % page)
            if not isinstance(lot, list):
                break
            tickets.extend(t for t in lot if isinstance(t, dict) and "pull_request" not in t)
            if len(lot) < 100:
                break
        return tickets

    def signaler(self, titre, corps, commentaire=None):
        """Ouvre le ticket, ou le commente s'il est déjà ouvert. Renvoie son numéro ou None."""
        titre = masquer(titre)[:200]
        if not self.disponible:
            dire("Ticket non envoyé (hors GitHub Actions) : %s" % titre)
            return None
        try:
            for ticket in self._ouverts():
                if ticket.get("title") == titre:
                    if commentaire:
                        self._appel("POST", "/issues/%s/comments" % ticket["number"],
                                    {"body": masquer(commentaire)})
                    return ticket.get("number")
            texte = "@%s\n\n%s" % (self.mention, masquer(corps))
            cree = self._appel("POST", "/issues", {"title": titre, "body": texte})
            dire("Ticket ouvert : %s" % titre)
            return cree.get("number")
        except ErreurAPI as e:
            avertir("Ticket impossible à envoyer (%s) : %s" % (e, titre))
            return None

    def fermer(self, titre=None, prefixe=None, commentaire=""):
        """Ferme les tickets ouverts au titre exact ou commençant par le préfixe."""
        fermes = []
        if not self.disponible:
            return fermes
        try:
            for ticket in self._ouverts():
                nom = str(ticket.get("title") or "")
                if (titre and nom == titre) or (prefixe and nom.startswith(prefixe)):
                    numero = ticket["number"]
                    if commentaire:
                        self._appel("POST", "/issues/%s/comments" % numero, {"body": masquer(commentaire)})
                    self._appel("PATCH", "/issues/%s" % numero,
                                {"state": "closed", "state_reason": "completed"})
                    fermes.append(numero)
                    dire("Ticket fermé : %s" % nom)
        except ErreurAPI as e:
            avertir("Ticket impossible à fermer (%s)" % e)
        return fermes


# ---------------------------------------------------------------- git

def git(racine, *arguments, verifier=True):
    resultat = subprocess.run(["git", "-C", racine] + list(arguments), capture_output=True, text=True)
    if verifier and resultat.returncode != 0:
        raise ErreurGit(masquer("git %s : %s" % (arguments[0], (resultat.stderr or resultat.stdout).strip()))[:500])
    return resultat


def synchroniser(racine, branche):
    """Récupère l'état le plus récent du dépôt avant d'agir (rebase des commits locaux)."""
    resultat = git(racine, "pull", "--rebase", "--autostash", "--quiet", "origin", branche, verifier=False)
    if resultat.returncode != 0:
        git(racine, "rebase", "--abort", verifier=False)
        raise ErreurGit(masquer("git pull : " + (resultat.stderr or resultat.stdout).strip())[:500])


def enregistrer(racine, chemins, message, temps, branche="main", pousser=True, essais=5):
    """Commit des chemins donnés puis push, avec rebase et nouvel essai si le dépôt a bougé.

    Renvoie True si un commit a été créé. Lève ErreurGit si le push reste impossible.
    """
    retenus = []
    for chemin in chemins:
        relatif = os.path.relpath(chemin, racine) if os.path.isabs(chemin) else chemin
        if os.path.exists(os.path.join(racine, relatif)):
            retenus.append(relatif)
        elif git(racine, "ls-files", "--error-unmatch", "--", relatif, verifier=False).returncode == 0:
            retenus.append(relatif)
    if not retenus:
        return False
    git(racine, "add", "-A", "--", *retenus)
    if git(racine, "diff", "--cached", "--quiet", verifier=False).returncode == 0:
        return False
    git(racine, "commit", "--quiet", "-m", masquer(message)[:1000])
    if not pousser:
        return True
    derniere = ""
    for essai in range(essais):
        resultat = git(racine, "push", "--quiet", "origin", "HEAD:" + branche, verifier=False)
        if resultat.returncode == 0:
            return True
        derniere = (resultat.stderr or resultat.stdout).strip()
        dire("Le dépôt a bougé pendant le passage : rebase puis nouvel essai (%d/%d)." % (essai + 1, essais))
        try:
            synchroniser(racine, branche)
        except ErreurGit as e:
            derniere = str(e)
        temps.attendre(2 * (essai + 1))
    raise ErreurGit(masquer("push impossible après %d essais : %s" % (essais, derniere))[:500])
