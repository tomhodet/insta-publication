#!/usr/bin/env python3
"""Publication automatique sur Instagram, pour tous les clients du dépôt.

Lancé par .github/workflows/publier.yml (toutes les 30 minutes, à la main, ou au
dépôt d'une demande dans clients/<slug>/demandes/). Bibliothèque standard uniquement.

Modes :
  (sans option)        publie les posts dus des clients actifs
  --simulation         aucun appel réseau, aucun fichier modifié : dit ce qui serait fait
  --a-blanc            crée les conteneurs du prochain post, attend FINISHED, ne publie pas
  --client SLUG        limite le passage à un client
  --date AAAA-MM-JJ    force le post de cette date (à blanc, sauf avec --publier-vraiment)
  --maintenant ISO     heure simulée du passage (tests)
  --demandes-seulement ne traite que les demandes par fichier
  --pousser            commit et push après chaque client (toujours dans le workflow)

Aucun secret n'est affiché : les jetons viennent de SECRETS_JSON et ne sortent jamais.
"""

import argparse
import glob
import os
import re
import sys
from datetime import date as Date
from datetime import timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import commun  # noqa: E402
from commun import (ErreurAPI, ErreurDonnees, ErreurGit, Instagram, Journal, Temps, Tickets,  # noqa: E402
                    avertir, dire, iso, signaler_erreur)

MARGE_ATTENTE = timedelta(minutes=29)   # un post dû dans moins de 29 min est attendu
BUDGET = timedelta(minutes=60)          # au-delà, le passage laisse la suite au suivant
DEMANDES_MAX = 10
VEILLE_JOURS = 21
PREFIXE_ECHEC = "Publication en échec"
PREFIXE_CALENDRIER = "Calendrier bientôt vide"
PREFIXE_DONNEES = "Fichiers du client illisibles"


class Resultat:
    """Ce qu'a donné le traitement d'un post (réel ou à blanc)."""

    def __init__(self):
        self.succes = False
        self.deja_paru = False
        self.media_id = ""
        self.etapes = []
        self.erreur = ""
        self.cause = ""          # jeton, secret_absent, donnees ou autre
        self.nb_images = 0
        self.commentaire = "aucun"   # ok, echec, aucun
        self.story = "aucune"        # ok, echec, aucune
        self.lieu = "aucun"          # ok, refuse, aucun
        self.relances = 0
        self.publie_le = ""          # instant de la publication elle-même

    def echec(self, erreur, cause="autre"):
        self.succes = False
        self.erreur = commun.masquer(str(erreur))[:600]
        self.cause = cause
        return self


# ---------------------------------------------------------------- choix du post

def choisir_post(client, calendrier, publies, maintenant):
    """Renvoie (post, échéance, secondes d'attente) pour le post à traiter, ou None.

    Dû : échéance atteinte, fenêtre de rattrapage ouverte, heure locale dans la plage.
    Presque dû : échéance dans moins de 29 minutes, on attendra l'heure exacte.
    """
    rattrapage = timedelta(hours=client["rattrapage_heures"])
    for post in calendrier:
        if commun.deja_paru(post, publies):
            continue
        quand = commun.echeance(post, client)
        if maintenant >= quand + rattrapage:
            continue  # fenêtre de rattrapage dépassée
        if quand <= maintenant:
            if commun.dans_plage(maintenant, client):
                return post, quand, 0.0
            return None
        if quand - maintenant < MARGE_ATTENTE and commun.dans_plage(quand, client):
            return post, quand, (quand - maintenant).total_seconds()
        return None
    return None


def prochain_post(client, calendrier, publies, maintenant):
    """Premier post non paru dont la fenêtre n'est pas dépassée."""
    rattrapage = timedelta(hours=client["rattrapage_heures"])
    for post in calendrier:
        if commun.deja_paru(post, publies):
            continue
        if maintenant < commun.echeance(post, client) + rattrapage:
            return post
    return None


def post_du(calendrier, date):
    for post in calendrier:
        if post.get("date") == date:
            return post
    return None


def titre_du(post):
    titre = re.sub(r"\s+", " ", str(post.get("titre") or "").replace("*", "")).strip()
    return titre[:80]


def description(post, client):
    """Phrase courte décrivant un post (simulation, journal)."""
    genre = post.get("type", "image")
    if genre == "carrousel":
        quoi = "carrousel de %d images" % commun.nombre_images(post)
    elif genre == "reel":
        quoi = "reel (expérimental)"
    else:
        quoi = "image seule"
    plus = ["légende de %d caractères" % len(str(post.get("legende") or ""))]
    if str(post.get("premier_commentaire") or "").strip():
        plus.append("premier commentaire")
    if client.get("story_auto") and post.get("story_url"):
        plus.append("story")
    if str(post.get("location_id") or client.get("location_id") or "").strip():
        plus.append("lieu")
    if client.get("alt_text") and post.get("alt_text"):
        plus.append("texte alternatif")
    return "%s, %s" % (quoi, ", ".join(plus))


# ---------------------------------------------------------------- appels Instagram d'un post

def retrouver(ig, post, strict=True):
    """Anti-doublon par la légende : identifiant du post s'il figure déjà sur le compte.

    strict=False sert entre deux essais de publication : un seul appel, et une erreur
    de lecture vaut « pas trouvé » (republier le même conteneur est sans risque de doublon,
    Instagram refuse de publier deux fois un conteneur).
    """
    debut = commun.debut_legende(post.get("legende"))
    if not debut:
        return None
    try:
        medias = ig.derniers_posts() if strict else ig.derniers_posts(delais=())
    except ErreurAPI:
        if strict:
            raise
        return None
    for media in medias:
        if isinstance(media, dict) and commun.debut_legende(media.get("caption")) == debut:
            return str(media.get("id") or "retrouve")
    return None


def preparer_conteneur(ig, client, post, resultat):
    """Crée les conteneurs du post et attend FINISHED. Renvoie l'identifiant à publier.

    Un lieu refusé ne bloque jamais : le conteneur est recréé sans location_id.
    """
    genre = post.get("type", "image")
    legende = str(post.get("legende") or "")
    alt = ""
    if client.get("alt_text") and post.get("alt_text"):
        alt = str(post["alt_text"])[:1000]
    lieu = str(post.get("location_id") or client.get("location_id") or "").strip()
    enfants = []

    if genre == "carrousel":
        images = [str(u) for u in (post.get("images") or [])]
        if not 2 <= len(images) <= 20:
            raise ErreurDonnees("un carrousel demande 2 à 20 images (%d trouvées)" % len(images))
        resultat.nb_images = len(images)
        for rang, url in enumerate(images, 1):
            champs = {"image_url": url, "is_carousel_item": True}
            if alt:
                champs["alt_text"] = alt
            enfants.append(ig.creer_conteneur(champs, etape="image %d/%d du carrousel" % (rang, len(images))))
        for rang, enfant in enumerate(enfants, 1):
            ig.attendre_pret(enfant, etape="préparation de l'image %d/%d" % (rang, len(enfants)))
        resultat.etapes.append("%d conteneurs d'image créés et prêts" % len(enfants))
    elif genre == "reel":
        if not post.get("video_url"):
            raise ErreurDonnees("un reel demande video_url")
        resultat.nb_images = 0
    else:
        if not post.get("image_url"):
            raise ErreurDonnees("un post image demande image_url")
        resultat.nb_images = 1

    def champs_finaux(avec_lieu):
        if genre == "carrousel":
            champs = {"media_type": "CAROUSEL", "children": ",".join(enfants), "caption": legende}
        elif genre == "reel":
            champs = {"media_type": "REELS", "video_url": str(post["video_url"]), "caption": legende}
            if post.get("couverture_url"):
                champs["cover_url"] = str(post["couverture_url"])
        else:
            champs = {"image_url": str(post["image_url"]), "caption": legende}
            if alt:
                champs["alt_text"] = alt
        if avec_lieu:
            champs["location_id"] = lieu
        return champs

    def creer(avec_lieu):
        nom = {"carrousel": "conteneur du carrousel", "reel": "conteneur du reel"}.get(genre, "conteneur de l'image")
        conteneur = ig.creer_conteneur(champs_finaux(avec_lieu), etape="création du " + nom)
        ig.attendre_pret(conteneur, etape="préparation du " + nom, maximum=900 if genre == "reel" else 300)
        return conteneur

    if not lieu:
        conteneur = creer(False)
    else:
        try:
            conteneur = creer(True)
            resultat.lieu = "ok"
        except ErreurAPI as e:
            if e.jeton_refuse or e.limite:
                raise
            resultat.etapes.append("lieu %s refusé (%s) : conteneur recréé sans lieu" % (lieu, e))
            conteneur = creer(False)
            resultat.lieu = "refuse"
    resultat.etapes.append("conteneur final prêt (FINISHED)")
    return conteneur


def publier_story(ig, url):
    ig.delais = commun.DELAIS_ACCESSOIRE
    conteneur = ig.creer_conteneur({"media_type": "STORIES", "image_url": str(url)}, etape="conteneur de la story")
    ig.attendre_pret(conteneur, etape="préparation de la story")
    return conteneur


# ---------------------------------------------------------------- passage

class Passage:
    def __init__(self, racine, args, temps):
        self.racine = racine
        self.args = args
        self.temps = temps
        self.config = commun.charger_config(racine)
        self.secrets = commun.charger_secrets()
        self.branche = self.config["branche"]
        self.tickets = Tickets(self.config, actif=not args.simulation)
        self.limite = temps.maintenant() + BUDGET
        self.echecs = 0           # publications en échec pendant ce passage (ticket ouvert)
        self.sans_alerte = 0      # échecs que personne ne verrait : le passage finit alors en erreur
        self.soucis_git = 0
        self.bilan = []

    # ------------------------------------------------------------ utilitaires

    def slugs(self):
        tous = commun.lister_slugs(self.racine)
        if self.args.client:
            if self.args.client not in tous:
                raise ErreurDonnees("client inconnu : %s" % self.args.client)
            return [self.args.client]
        return tous

    def synchroniser(self):
        if not self.args.pousser:
            return
        try:
            commun.synchroniser(self.racine, self.branche)
        except ErreurGit as e:
            avertir("Synchronisation du dépôt impossible (%s)." % e)

    def enregistrer(self, chemins, message):
        if not self.args.pousser:
            return
        try:
            commun.enregistrer(self.racine, chemins, message, self.temps, self.branche)
        except ErreurGit as e:
            self.soucis_git += 1
            signaler_erreur("État non enregistré dans le dépôt : %s" % e)

    def suivi(self, slug):
        try:
            lu = commun.lire_json(commun.chemin_etat(self.racine, slug, "suivi.json"), {})
        except ErreurDonnees:
            lu = {}
        return lu if isinstance(lu, dict) else {}

    def ecrire_suivi(self, slug, suivi):
        chemin = commun.chemin_etat(self.racine, slug, "suivi.json")
        propre = {k: v for k, v in suivi.items() if v}
        try:
            ancien = commun.lire_json(chemin, {})
        except ErreurDonnees:
            ancien = None
        if propre != ancien:
            commun.ecrire_json(chemin, propre)

    def noter_bilan(self, ligne):
        self.bilan.append(commun.masquer(ligne))

    def instagram(self, client, jeton):
        slug = client["slug"]
        return Instagram(self.config["api_base"], client["ig_user_id"], jeton, self.temps,
                         noter=lambda message: dire("[%s] %s" % (slug, message)), limite=self.limite)

    # ------------------------------------------------------------ un post

    def executer_post(self, client, post, jeton, a_blanc):
        """Enchaîne les appels Instagram d'un post. Ne lève rien : renvoie un Resultat."""
        resultat = Resultat()
        resultat.nb_images = commun.nombre_images(post)
        ig = self.instagram(client, jeton)
        try:
            if a_blanc:
                moi = ig.moi()
                compte = str(moi.get("username") or "")
                if str(moi.get("user_id") or "") != client["ig_user_id"]:
                    raise ErreurDonnees("le jeton appartient au compte @%s, pas au compte attendu (ig_user_id)" % compte)
                resultat.etapes.append("jeton accepté, compte @%s" % compte)
            else:
                trouve = retrouver(ig, post)
                if trouve:
                    resultat.succes = True
                    resultat.deja_paru = True
                    resultat.media_id = trouve
                    resultat.etapes.append("légende déjà présente sur le compte : rien n'est republié")
                    return resultat
                resultat.etapes.append("anti-doublon : légende absente des 10 derniers posts")
            conteneur = preparer_conteneur(ig, client, post, resultat)
            if a_blanc:
                if client.get("story_auto") and post.get("story_url"):
                    publier_story(ig, post["story_url"])
                    resultat.etapes.append("conteneur de story prêt (FINISHED)")
                resultat.etapes.append("test à blanc : rien n'a été publié")
                resultat.succes = True
                resultat.relances = ig.relances
                return resultat
            resultat.media_id = ig.publier(conteneur, avant_relance=lambda: retrouver(ig, post, strict=False))
            resultat.publie_le = iso(self.temps.maintenant())
            resultat.succes = True
            resultat.etapes.append("post publié")
        except ErreurAPI as e:
            resultat.relances = ig.relances
            return resultat.echec(e, "jeton" if e.jeton_refuse else "autre")
        except ErreurDonnees as e:
            resultat.relances = ig.relances
            return resultat.echec(e, "donnees")

        # Le post est paru. Le commentaire et la story sont accessoires : leur échec est noté, sans plus.
        commentaire = str(post.get("premier_commentaire") or "").strip()
        if commentaire:
            try:
                self.temps.attendre(10)
                ig.commenter(resultat.media_id, commentaire)
                resultat.commentaire = "ok"
                resultat.etapes.append("premier commentaire posté")
            except ErreurAPI as e:
                resultat.commentaire = "echec"
                resultat.etapes.append("premier commentaire en échec (%s)" % e)
        if client.get("story_auto") and post.get("story_url"):
            try:
                story = publier_story(ig, post["story_url"])
                ig.publier(story, etape="publication de la story")
                resultat.story = "ok"
                resultat.etapes.append("story publiée")
            except ErreurAPI as e:
                resultat.story = "echec"
                resultat.etapes.append("story en échec (%s)" % e)
        resultat.relances = ig.relances
        return resultat

    # ------------------------------------------------------------ publication réelle

    def publier_client(self, slug, date_attendue, force=False):
        """Publie le post dû d'un client, écrit l'état et le journal, commit et push."""
        self.synchroniser()  # le calendrier a pu changer pendant l'attente (annulation, déplacement)
        try:
            client = commun.charger_client(self.racine, slug)
            calendrier = commun.charger_calendrier(self.racine, slug)
            publies = commun.charger_publies(self.racine, slug)
        except ErreurDonnees as e:
            self.donnees_illisibles(slug, e)
            return
        if commun.est_exemple(slug) or not client["actif"]:
            dire("[%s] publication suspendue (actif: false) : rien n'est publié." % slug)
            self.noter_bilan("- `%s` : suspendu, rien n'est publié" % slug)
            return
        maintenant = self.temps.maintenant()
        if force:
            post = post_du(calendrier, date_attendue)
            if post is None:
                signaler_erreur("[%s] aucun post daté du %s dans le calendrier." % (slug, date_attendue))
                self.sans_alerte += 1
                return
            if commun.deja_paru(post, publies):
                dire("[%s] le post du %s est déjà paru : rien n'est republié." % (slug, date_attendue))
                return
        else:
            choix = choisir_post(client, calendrier, publies, maintenant)
            # Tolérance d'une minute : après l'attente, l'horloge peut être en retard de quelques secondes.
            if not choix or choix[0]["date"] != date_attendue or choix[2] > 60:
                dire("[%s] le post du %s n'est plus à publier (calendrier modifié ou déjà paru)." % (slug, date_attendue))
                return
            post = choix[0]

        journal = Journal(self.racine, slug, self.temps)
        suivi = self.suivi(slug)
        jeton = self.secrets.get(client["secret_jeton"], "")
        if not jeton:
            resultat = Resultat().echec("le secret %s est absent du dépôt ou vide" % client["secret_jeton"],
                                        "secret_absent")
        else:
            dire("[%s] post du %s : %s" % (slug, post["date"], description(post, client)))
            resultat = self.executer_post(client, post, jeton, a_blanc=False)

        if resultat.succes:
            self.apres_succes(client, post, publies, resultat, journal, suivi)
        else:
            self.apres_echec(client, post, resultat, journal, suivi)
        journal.enregistrer()
        self.ecrire_suivi(slug, suivi)
        if resultat.succes:
            message = "[%s] post du %s paru" % (slug, post["date"])
        else:
            message = "[%s] post du %s : échec noté" % (slug, post["date"])
        self.enregistrer([os.path.join("clients", slug, "etat")], message)

    def apres_succes(self, client, post, publies, resultat, journal, suivi):
        slug = client["slug"]
        maintenant = self.temps.maintenant()
        entree = {
            "date": post["date"],
            "id": str(post.get("id") or ""),
            "titre": titre_du(post),
            "debut_legende": commun.debut_legende(post.get("legende")),
            "type": post.get("type", "image"),
            "nb_images": resultat.nb_images,
            "media_id": resultat.media_id,
            "publie_le": resultat.publie_le or iso(maintenant),
            "origine": "retrouve" if resultat.deja_paru else "publication",
            "commentaire": resultat.commentaire,
            "story": resultat.story,
            "lieu": resultat.lieu,
        }
        publies.append(entree)
        commun.ecrire_json(commun.chemin_etat(self.racine, slug, "publies.json"), publies)
        if resultat.deja_paru:
            journal.noter("avertissement", "deja_paru",
                          "post du %s déjà présent sur le compte (même début de légende) : noté comme paru, "
                          "rien n'est republié ; commentaire et story non vérifiés" % post["date"],
                          date_post=post["date"])
            self.noter_bilan("- `%s` : post du %s déjà présent sur le compte, noté comme paru" % (slug, post["date"]))
        else:
            detail = "post du %s paru (%s)" % (post["date"], description(post, client))
            if resultat.relances:
                detail += ", après %d relance(s)" % resultat.relances
            journal.noter("info", "publication", detail, date_post=post["date"], media_id=resultat.media_id)
            self.noter_bilan("- `%s` : post du %s **paru**" % (slug, post["date"]))
        if resultat.lieu == "refuse":
            journal.noter("avertissement", "lieu_refuse",
                          "location_id refusé par Instagram : post du %s publié sans lieu" % post["date"],
                          date_post=post["date"])
        if resultat.commentaire == "echec":
            journal.noter("avertissement", "commentaire_echec",
                          "le post du %s est paru, mais sans son premier commentaire : %s"
                          % (post["date"], next((e for e in resultat.etapes if e.startswith("premier commentaire en échec")), "")),
                          date_post=post["date"])
        if resultat.story == "echec":
            journal.noter("avertissement", "story_echec",
                          "le post du %s est paru, mais sans sa story : %s"
                          % (post["date"], next((e for e in resultat.etapes if e.startswith("story en échec")), "")),
                          date_post=post["date"])
        if suivi.get("incident"):
            fuseau = client["fuseau"]
            self.tickets.fermer(
                prefixe="[%s] %s" % (slug, PREFIXE_ECHEC),
                commentaire="Résolu : le post du %s est paru le %s. Fermeture automatique."
                % (post["date"], commun.heure_locale(maintenant, fuseau)))
            journal.noter("info", "incident_clos", "incident clos par la publication du %s" % post["date"])
            suivi["incident"] = None

    def apres_echec(self, client, post, resultat, journal, suivi):
        slug = client["slug"]
        maintenant = self.temps.maintenant()
        incident = suivi.get("incident") or {}
        meme = incident.get("date_post") == post["date"] and not incident.get("abandonne")
        if resultat.cause == "secret_absent" and meme and incident.get("cause") == "secret_absent":
            avertir("[%s] secret %s toujours absent : post du %s non publié." % (slug, client["secret_jeton"], post["date"]))
            return  # déjà signalé : ni journal ni ticket à chaque passage
        if not meme:
            incident = {"date_post": post["date"], "depuis": iso(maintenant), "tentatives": 0}
        incident["tentatives"] = int(incident.get("tentatives", 0)) + 1
        incident["dernier_essai"] = iso(maintenant)
        incident["message"] = resultat.erreur
        incident["cause"] = resultat.cause
        fin = commun.echeance(post, client) + timedelta(hours=client["rattrapage_heures"])
        titre = "[%s] %s (post du %s)" % (slug, PREFIXE_ECHEC, post["date"])
        if resultat.cause == "secret_absent":
            journal.noter("avertissement", "secret_absent",
                          "post du %s non publié : %s" % (post["date"], resultat.erreur), date_post=post["date"])
            self.noter_bilan("- `%s` : post du %s non publié, secret absent" % (slug, post["date"]))
        else:
            journal.noter("erreur", "publication_echec",
                          "post du %s non publié (essai %d de la journée) : %s"
                          % (post["date"], incident["tentatives"], resultat.erreur),
                          date_post=post["date"], relances=resultat.relances)
            self.noter_bilan("- `%s` : post du %s **en échec** : %s" % (slug, post["date"], resultat.erreur))
            self.echecs += 1
        commentaire = None
        if incident["tentatives"] in (2, 3) or incident["tentatives"] % 6 == 0:
            commentaire = "Nouvel échec (essai %d) le %s : %s" % (
                incident["tentatives"], commun.heure_locale(maintenant, client["fuseau"]), resultat.erreur)
        numero = self.tickets.signaler(titre, self.corps_echec(client, post, resultat, fin), commentaire)
        if numero is not None:
            incident["ticket"] = numero
        elif resultat.cause != "secret_absent":
            self.sans_alerte += 1   # pas de ticket : le passage en erreur sert d'alerte de secours
        suivi["incident"] = incident

    def corps_echec(self, client, post, resultat, fin):
        slug = client["slug"]
        lignes = [
            "La publication Instagram de **%s** (`%s`) a échoué." % (client.get("nom", slug), slug),
            "",
            "- Post : %s à %s%s" % (post["date"], commun.heure_du_post(post, client),
                                    (", « %s »" % titre_du(post)) if titre_du(post) else ""),
            "- Erreur : %s" % resultat.erreur,
            "",
        ]
        if resultat.cause == "jeton":
            lignes += [
                "Le jeton Instagram est refusé (code 190). Le robot ne peut pas le réparer seul.",
                "À faire : créer un nouveau jeton pour ce compte et remplacer le secret `%s` "
                "(voir INSTALLATION.md, partie « Pour chaque nouveau client »)." % client["secret_jeton"],
            ]
        elif resultat.cause == "secret_absent":
            lignes += [
                "Le secret `%s` n'existe pas dans ce dépôt, ou il est vide." % client["secret_jeton"],
                "À faire : l'ajouter (voir INSTALLATION.md, partie « Pour chaque nouveau client »).",
            ]
        elif resultat.cause == "donnees":
            lignes += ["Le calendrier contient une erreur pour ce post. À faire : le corriger, puis attendre le passage suivant."]
        else:
            lignes += ["Rien à faire pour l'instant : l'erreur vient d'Instagram et peut être passagère."]
        lignes += [
            "",
            "Le robot réessaie à chaque passage (toutes les 30 minutes) jusqu'au %s." % commun.heure_locale(fin, client["fuseau"]),
            "Passé ce délai, le post n'est pas paru : changez sa date dans le calendrier pour le reprogrammer (voir README.md).",
            "Ce ticket se ferme seul dès qu'un post paraît.",
            "",
            "Détail : `clients/%s/etat/journal.json`." % slug,
        ]
        return "\n".join(lignes)

    def donnees_illisibles(self, slug, erreur):
        signaler_erreur("[%s] %s" % (slug, erreur))
        self.noter_bilan("- `%s` : fichiers illisibles (%s)" % (slug, erreur))
        self.echecs += 1
        numero = self.tickets.signaler(
            "[%s] %s" % (slug, PREFIXE_DONNEES),
            "Le robot ne peut pas lire les fichiers de `clients/%s` : %s.\n\n"
            "Rien n'est publié pour ce client tant que le fichier n'est pas corrigé. "
            "Le contrôle « Vérifier » de l'onglet Actions indique l'erreur.\n"
            "Ce ticket se ferme seul dès que les fichiers sont de nouveau lisibles." % (slug, erreur))
        if numero is None:
            self.sans_alerte += 1
        if commun.MOTIF_SLUG.match(slug):
            suivi = self.suivi(slug)
            if not suivi.get("donnees_illisibles"):
                suivi["donnees_illisibles"] = iso(self.temps.maintenant())
                self.ecrire_suivi(slug, suivi)
                self.enregistrer([os.path.join("clients", slug, "etat")], "[%s] fichiers illisibles : noté" % slug)

    def imprevu(self, ou, erreur):
        commun.signaler_imprevu(ou, erreur)
        self.noter_bilan("- %s : erreur imprévue (%s)" % (ou, type(erreur).__name__))
        self.sans_alerte += 1

    def publier_dus(self):
        taches = []
        for slug in self.slugs():
            if commun.est_exemple(slug):
                continue
            try:
                client = commun.charger_client(self.racine, slug)
                calendrier = commun.charger_calendrier(self.racine, slug)
                publies = commun.charger_publies(self.racine, slug)
            except ErreurDonnees as e:
                self.donnees_illisibles(slug, e)
                continue
            if not client["actif"]:
                dire("[%s] publication suspendue (actif: false)." % slug)
                continue
            choix = choisir_post(client, calendrier, publies, self.temps.maintenant())
            if choix is None:
                dire("[%s] rien à publier maintenant." % slug)
                continue
            taches.append((choix[1], slug, choix[0]["date"]))
        taches.sort()
        for quand, slug, date in taches:
            attente = (quand - self.temps.maintenant()).total_seconds()
            if attente > 0:
                dire("[%s] post du %s prévu dans %d min : attente de l'heure exacte." % (slug, date, round(attente / 60)))
                self.temps.attendre(attente)
            if self.temps.maintenant() > self.limite:
                avertir("[%s] temps imparti dépassé : le post du %s est laissé au passage suivant." % (slug, date))
                continue
            try:
                self.publier_client(slug, date)
            except Exception as e:  # un client en panne ne doit jamais bloquer les suivants
                self.imprevu("[%s] publication" % slug, e)

    # ------------------------------------------------------------ veille

    def veiller(self):
        """Incidents dont la fenêtre est dépassée, calendriers bientôt vides, fichiers redevenus lisibles."""
        for slug in self.slugs():
            if commun.est_exemple(slug):
                continue
            try:
                self.veiller_client(slug)
            except Exception as e:
                self.imprevu("[%s] veille" % slug, e)

    def veiller_client(self, slug):
        try:
            client = commun.charger_client(self.racine, slug)
            calendrier = commun.charger_calendrier(self.racine, slug)
            publies = commun.charger_publies(self.racine, slug)
        except ErreurDonnees:
            return
        journal = Journal(self.racine, slug, self.temps)
        suivi = self.suivi(slug)
        maintenant = self.temps.maintenant()

        incident = suivi.get("incident")
        if incident and not incident.get("abandonne"):
            titre = "[%s] %s (post du %s)" % (slug, PREFIXE_ECHEC, incident.get("date_post"))
            post = post_du(calendrier, incident.get("date_post"))
            if post is None or commun.deja_paru(post, publies):
                self.tickets.fermer(titre=titre, commentaire="Le post du %s a été retiré du calendrier, "
                                    "déplacé ou est paru : fermeture automatique." % incident.get("date_post"))
                journal.noter("info", "incident_clos", "incident du %s clos : post retiré, déplacé ou paru"
                              % incident.get("date_post"))
                suivi["incident"] = None
            elif maintenant >= commun.echeance(post, client) + timedelta(hours=client["rattrapage_heures"]):
                incident["abandonne"] = True
                message = ("La fenêtre de rattrapage est dépassée : le post du %s n'est pas paru. "
                           "Pour le publier quand même, changez sa date dans le calendrier." % post["date"])
                journal.noter("erreur", "post_manque", message, date_post=post["date"])
                self.tickets.signaler(titre, message, commentaire=message)

        alerte = suivi.get("alerte_calendrier") or {}
        if client["actif"]:
            fin = calendrier[-1]["date"] if calendrier else ""
            aujourd_hui = maintenant.astimezone(ZoneInfo(client["fuseau"])).date()
            reste = (Date.fromisoformat(fin) - aujourd_hui).days if fin else -1
            cle = fin or "vide"
            if reste < VEILLE_JOURS and alerte.get("fin") != cle:
                if alerte.get("titre"):
                    self.tickets.fermer(titre=alerte["titre"], commentaire="Remplacé par une alerte plus récente.")
                if fin:
                    titre = "[%s] %s (dernier post le %s)" % (slug, PREFIXE_CALENDRIER, fin)
                    corps = ("Le calendrier de **%s** (`%s`) se termine le %s, dans %d jour(s).\n\n"
                             "Après cette date, plus rien ne paraîtra sur ce compte.\n"
                             "À faire : préparer la suite et l'ajouter à `clients/%s/calendrier.json`.\n"
                             "Ce ticket se ferme seul quand le calendrier est prolongé."
                             % (client.get("nom", slug), slug, fin, max(reste, 0), slug))
                else:
                    titre = "[%s] %s (aucun post)" % (slug, PREFIXE_CALENDRIER)
                    corps = ("Le client **%s** (`%s`) est actif mais son calendrier est vide.\n\n"
                             "À faire : ajouter des posts à `clients/%s/calendrier.json`, ou passer `actif` à `false`."
                             % (client.get("nom", slug), slug, slug))
                numero = self.tickets.signaler(titre, corps)
                if numero is not None:
                    suivi["alerte_calendrier"] = {"fin": cle, "titre": titre, "ticket": numero,
                                                  "signalee_le": iso(maintenant)}
                    journal.noter("avertissement", "calendrier_bientot_vide",
                                  "calendrier terminé le %s : ticket ouvert" % (fin or "(vide)"))
            elif reste >= VEILLE_JOURS and alerte:
                self.tickets.fermer(titre=alerte.get("titre"),
                                    commentaire="Calendrier prolongé jusqu'au %s : fermeture automatique." % fin)
                journal.noter("info", "calendrier_prolonge", "calendrier prolongé jusqu'au %s" % fin)
                suivi["alerte_calendrier"] = None

        if suivi.get("donnees_illisibles"):
            self.tickets.fermer(titre="[%s] %s" % (slug, PREFIXE_DONNEES),
                                commentaire="Les fichiers du client sont de nouveau lisibles : fermeture automatique.")
            journal.noter("info", "incident_clos", "fichiers du client de nouveau lisibles")
            suivi["donnees_illisibles"] = None
        change = journal.enregistrer() is not None
        self.ecrire_suivi(slug, suivi)
        if change:
            self.enregistrer([os.path.join("clients", slug, "etat")], "[%s] veille : suivi mis à jour" % slug)

    # ------------------------------------------------------------ tests à blanc

    def tester_a_blanc(self, client, journal, date=None, demande=""):
        """Crée les conteneurs d'un post sans jamais publier. Écrit etat/dernier_test.json."""
        slug = client["slug"]
        bilan = {"action": "test_a_blanc", "demande": demande, "date": date or "",
                 "fait_le": iso(self.temps.maintenant()), "succes": False, "publie": False,
                 "etapes": [], "erreur": "", "nb_images": 0}
        post = None
        try:
            calendrier = commun.charger_calendrier(self.racine, slug)
            publies = commun.charger_publies(self.racine, slug)
            if date:
                post = post_du(calendrier, date)
                if post is None:
                    raise ErreurDonnees("aucun post daté du %s dans le calendrier" % date)
            else:
                post = prochain_post(client, calendrier, publies, self.temps.maintenant())
                if post is None:
                    raise ErreurDonnees("aucun post à venir dans le calendrier")
            bilan["date"] = post["date"]
            bilan["nb_images"] = commun.nombre_images(post)
            jeton = self.secrets.get(client["secret_jeton"], "")
            if not jeton:
                raise ErreurDonnees("le secret %s est absent du dépôt ou vide" % client["secret_jeton"])
            dire("[%s] test à blanc du post du %s : %s" % (slug, post["date"], description(post, client)))
            resultat = self.executer_post(client, post, jeton, a_blanc=True)
            bilan["succes"] = resultat.succes
            bilan["etapes"] = [commun.masquer(e) for e in resultat.etapes]
            bilan["erreur"] = resultat.erreur
            bilan["nb_images"] = resultat.nb_images
            if resultat.lieu != "aucun":
                bilan["lieu"] = resultat.lieu
        except ErreurDonnees as e:
            bilan["erreur"] = commun.masquer(str(e))
        commun.ecrire_json(commun.chemin_etat(self.racine, slug, "dernier_test.json"), bilan)
        if bilan["succes"]:
            journal.noter("info", "test_a_blanc", "test à blanc du post du %s réussi, rien n'a été publié"
                          % bilan["date"], date_post=bilan["date"])
            self.noter_bilan("- `%s` : test à blanc du %s **réussi** (rien n'a été publié)" % (slug, bilan["date"]))
        else:
            journal.noter("avertissement", "test_a_blanc", "test à blanc du post du %s en échec : %s"
                          % (bilan["date"] or "?", bilan["erreur"]), date_post=bilan["date"])
            self.noter_bilan("- `%s` : test à blanc du %s **en échec** : %s" % (slug, bilan["date"] or "?", bilan["erreur"]))
        return bilan

    def verifier_jeton(self, client, journal, demande=""):
        """Appelle /me et compare user_id à ig_user_id. Écrit etat/verification_jeton.json."""
        slug = client["slug"]
        bilan = {"action": "verifier_jeton", "demande": demande, "fait_le": iso(self.temps.maintenant()),
                 "succes": False, "compte": "", "ig_user_id_du_jeton": "", "concordance": False, "erreur": ""}
        jeton = self.secrets.get(client["secret_jeton"], "")
        if not jeton:
            bilan["erreur"] = "le secret %s est absent du dépôt ou vide" % client["secret_jeton"]
        else:
            try:
                moi = self.instagram(client, jeton).moi()
                bilan["compte"] = str(moi.get("username") or "")
                bilan["ig_user_id_du_jeton"] = str(moi.get("user_id") or "")   # identifiant public, utile à la mise en place
                bilan["concordance"] = bilan["ig_user_id_du_jeton"] == client["ig_user_id"]
                bilan["succes"] = bilan["concordance"]
                if not bilan["concordance"]:
                    bilan["erreur"] = ("le jeton est valide mais appartient à un autre compte que celui de "
                                       "client.json (ig_user_id)")
            except ErreurAPI as e:
                bilan["erreur"] = str(e)
        commun.ecrire_json(commun.chemin_etat(self.racine, slug, "verification_jeton.json"), bilan)
        if bilan["succes"]:
            journal.noter("info", "verifier_jeton", "jeton accepté, compte @%s, identifiant conforme" % bilan["compte"])
        else:
            journal.noter("avertissement", "verifier_jeton", "vérification du jeton en échec : %s" % bilan["erreur"])
        self.noter_bilan("- `%s` : vérification du jeton %s" % (slug, "**réussie**" if bilan["succes"] else "**en échec**"))
        return bilan

    def tests_manuels(self):
        """Mode --a-blanc ou --date sans --publier-vraiment, lancé à la main."""
        for slug in self.slugs():
            if commun.est_exemple(slug) and not self.args.client:
                continue
            try:
                client = commun.charger_client(self.racine, slug)
            except ErreurDonnees as e:
                self.donnees_illisibles(slug, e)
                continue
            journal = Journal(self.racine, slug, self.temps)
            try:
                self.tester_a_blanc(client, journal, date=self.args.date)
            except Exception as e:
                self.imprevu("[%s] test à blanc" % slug, e)
            journal.enregistrer()
            self.enregistrer([os.path.join("clients", slug, "etat")], "[%s] test à blanc" % slug)

    # ------------------------------------------------------------ demandes par fichier

    def traiter_demandes(self):
        """Traite clients/<slug>/demandes/*.json. Aucune action qui publie n'est acceptée ici."""
        chemins = sorted(glob.glob(os.path.join(self.racine, "clients", "*", "demandes", "*.json")))
        if len(chemins) > DEMANDES_MAX:
            avertir("%d demandes en attente : %d traitées à ce passage." % (len(chemins), DEMANDES_MAX))
        for chemin in chemins[:DEMANDES_MAX]:
            slug = os.path.basename(os.path.dirname(os.path.dirname(chemin)))
            if self.args.client and slug != self.args.client:
                continue
            try:
                self.traiter_demande(chemin, slug)
            except Exception as e:
                self.imprevu("demande %s" % os.path.relpath(chemin, self.racine), e)

    def traiter_demande(self, chemin, slug):
        nom = re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.basename(chemin)[:-5])[:80]
        relatif = os.path.relpath(chemin, self.racine)
        try:
            client = commun.charger_client(self.racine, slug)
        except ErreurDonnees as e:
            os.remove(chemin)
            avertir("Demande %s refusée : %s" % (relatif, e))
            self.noter_bilan("- demande `%s` refusée : client inconnu ou invalide" % relatif)
            self.enregistrer([relatif], "Demande refusée : %s/%s (client inconnu ou invalide)" % (slug, nom))
            return
        journal = Journal(self.racine, slug, self.temps)
        try:
            demande = commun.lire_json(chemin)
        except ErreurDonnees:
            demande = None
        action = demande.get("action") if isinstance(demande, dict) else None
        if action == "test_a_blanc":
            date = str(demande.get("date") or "").strip()
            if date and not commun.MOTIF_DATE.match(date):
                journal.noter("avertissement", "demande_refusee",
                              "demande %s refusée : date illisible (AAAA-MM-JJ attendu)" % nom)
                message = "Demande refusée : %s/%s (date illisible)" % (slug, nom)
            else:
                bilan = self.tester_a_blanc(client, journal, date=date or None, demande=nom)
                message = "Demande %s/%s : test à blanc du %s %s" % (
                    slug, nom, bilan["date"] or "?", "réussi" if bilan["succes"] else "en échec")
        elif action == "verifier_jeton":
            bilan = self.verifier_jeton(client, journal, demande=nom)
            message = "Demande %s/%s : jeton %s" % (slug, nom, "vérifié" if bilan["succes"] else "en échec")
        else:
            lisible = re.sub(r"[^A-Za-z0-9_-]", "_", str(action))[:40] if action is not None else "absente"
            if demande is None:
                raison = "fichier JSON illisible"
            else:
                raison = "action « %s » non autorisée (seules test_a_blanc et verifier_jeton le sont)" % lisible
            journal.noter("avertissement", "demande_refusee", "demande %s refusée : %s" % (nom, raison))
            self.noter_bilan("- `%s` : demande `%s` refusée (%s)" % (slug, nom, raison))
            message = "Demande refusée : %s/%s (%s)" % (slug, nom, "illisible" if demande is None else "action non autorisée")
        os.remove(chemin)
        journal.enregistrer()
        self.enregistrer([relatif, os.path.join("clients", slug, "etat")], message)

    # ------------------------------------------------------------ ETAT.md

    def bloc_etat(self, slug, jetons):
        def cellule(texte):
            return re.sub(r"\s+", " ", commun.masquer(str(texte))).replace("|", "/").strip()

        lignes = []
        try:
            client = commun.charger_client(self.racine, slug)
            calendrier = commun.charger_calendrier(self.racine, slug)
            publies = commun.charger_publies(self.racine, slug)
        except ErreurDonnees as e:
            return ["## `%s`" % slug, "", "Fichiers illisibles : %s. Rien n'est publié pour ce client." % cellule(e), ""]
        fuseau = client["fuseau"]
        maintenant = self.temps.maintenant()
        lignes += ["## %s (`%s`)" % (cellule(client.get("nom", slug)), slug), "", "| Élément | État |", "|---|---|"]
        lignes.append("| Publication automatique | %s |" % ("active" if client["actif"] else "suspendue (`actif: false`)"))

        if publies:
            dernier = max(publies, key=lambda p: str(p.get("publie_le", "")))
            texte = "%s (post du %s%s)" % (commun.heure_locale(dernier["publie_le"], fuseau) if dernier.get("publie_le") else "?",
                                           dernier.get("date", "?"),
                                           (", « %s »" % dernier["titre"]) if dernier.get("titre") else "")
        else:
            texte = "aucun"
        lignes.append("| Dernier post paru | %s |" % cellule(texte))

        suivant = prochain_post(client, calendrier, publies, maintenant)
        if suivant:
            texte = "%s à %s%s" % (suivant["date"], commun.heure_du_post(suivant, client),
                                   (", « %s »" % titre_du(suivant)) if titre_du(suivant) else "")
        else:
            texte = "aucun"
        lignes.append("| Prochain post | %s |" % cellule(texte))

        rattrapage = timedelta(hours=client["rattrapage_heures"])
        a_venir = [p for p in calendrier if not commun.deja_paru(p, publies)
                   and maintenant < commun.echeance(p, client) + rattrapage]
        if calendrier:
            texte = "%s (%d post(s) à venir)" % (calendrier[-1]["date"], len(a_venir))
        else:
            texte = "calendrier vide"
        lignes.append("| Fin du calendrier | %s |" % cellule(texte))

        info = (jetons.get("clients") or {}).get(slug) or {}
        if client["secret_jeton"] not in self.secrets:
            texte = "secret `%s` absent du dépôt" % client["secret_jeton"]
        elif info.get("dernier_succes"):
            texte = "renouvelé le %s" % str(info["dernier_succes"])[:10]
            if info.get("valable_jusqu_au"):
                texte += ", valable jusqu'au %s" % info["valable_jusqu_au"]
            if info.get("resultat") not in (None, "ok"):
                texte += " ; dernier essai en échec"
        else:
            texte = "secret présent, pas encore renouvelé par le robot"
        lignes.append("| Jeton Instagram | %s |" % cellule(texte))

        try:
            test = commun.lire_json(commun.chemin_etat(self.racine, slug, "dernier_test.json"))
        except ErreurDonnees:
            test = None
        if isinstance(test, dict):
            texte = "%s : %s (post du %s)" % (str(test.get("fait_le", ""))[:10],
                                             "réussi" if test.get("succes") else "en échec", test.get("date") or "?")
        else:
            texte = "aucun"
        lignes.append("| Dernier test à blanc | %s |" % cellule(texte))

        suivi = self.suivi(slug)
        incident = suivi.get("incident")
        if incident:
            texte = "oui, post du %s, depuis le %s : %s" % (
                incident.get("date_post"), commun.heure_locale(incident["depuis"], fuseau) if incident.get("depuis") else "?",
                str(incident.get("message", ""))[:160])
            if incident.get("abandonne"):
                texte += " ; post non paru, fenêtre dépassée"
            if incident.get("ticket"):
                texte += " (ticket n° %s)" % incident["ticket"]
        else:
            texte = "aucun"
        lignes.append("| Incident ouvert | %s |" % cellule(texte))
        alerte = suivi.get("alerte_calendrier")
        if alerte:
            lignes.append("| Alerte | calendrier bientôt vide (ticket n° %s) |" % cellule(alerte.get("ticket", "?")))
        lignes.append("")
        return lignes

    def ecrire_etat_md(self):
        """Régénère ETAT.md. N'écrit et ne commite que si le contenu a changé."""
        try:
            jetons = commun.lire_json(os.path.join(self.racine, "etat", "jetons.json"), {})
        except ErreurDonnees:
            jetons = {}
        if not isinstance(jetons, dict):
            jetons = {}
        corps = []
        for slug in commun.lister_slugs(self.racine):
            if commun.est_exemple(slug):
                continue
            try:
                corps += self.bloc_etat(slug, jetons)
            except Exception as e:  # un état abîmé ne doit jamais empêcher d'écrire le reste
                corps += ["## `%s`" % slug, "", "État illisible (%s)." % type(e).__name__, ""]
        if not corps:
            corps = ["Aucun client pour l'instant.", ""]
        github = jetons.get("jeton_github") or {}
        if github.get("etat"):
            ligne = "Jeton GitHub `GH_PAT_SECRETS` : %s" % {
                "ok": "valide", "sans_expiration": "valide, sans date d'expiration",
                "expire_bientot": "expire bientôt", "absent": "absent", "refuse": "refusé",
                "inconnu": "non vérifié"}.get(github["etat"], github["etat"])
            if github.get("expire_le"):
                ligne += " (expire le %s)" % github["expire_le"]
            corps += [ligne + ".", ""]
        marque = "Dernier changement : "
        chemin = os.path.join(self.racine, "ETAT.md")
        ancien = ""
        if os.path.exists(chemin):
            with open(chemin, "r", encoding="utf-8") as f:
                ancien = f.read()

        def sans_date(texte):
            return "\n".join(l for l in texte.splitlines() if not l.startswith(marque)).strip()

        entete = ["# État des publications", "",
                  "Fichier écrit par le robot quand quelque chose change. Ne le modifiez pas à la main.", ""]
        fuseau = str(self.config.get("fuseau") or "Europe/Paris")
        try:
            quand = commun.heure_locale(self.temps.maintenant(), fuseau)
        except Exception:
            quand = commun.heure_locale(self.temps.maintenant(), "Europe/Paris")
        nouveau = "\n".join(entete + [marque + quand + " (%s)" % fuseau, ""] + corps).rstrip() + "\n"
        nouveau = commun.masquer(nouveau)
        if sans_date(nouveau) == sans_date(ancien):
            return False
        with open(chemin, "w", encoding="utf-8") as f:
            f.write(nouveau)
        dire("ETAT.md mis à jour.")
        self.enregistrer(["ETAT.md"], "ETAT.md : mise à jour")
        return True

    # ------------------------------------------------------------ simulation

    def simuler(self):
        dire("SIMULATION : aucun appel réseau, aucun fichier modifié.")
        maintenant = self.temps.maintenant()
        for slug in self.slugs():
            try:
                client = commun.charger_client(self.racine, slug)
                calendrier = commun.charger_calendrier(self.racine, slug)
                publies = commun.charger_publies(self.racine, slug)
            except ErreurDonnees as e:
                avertir("[%s] %s" % (slug, e))
                continue
            if commun.est_exemple(slug):
                etat = "modèle, ne publie jamais"
            else:
                etat = "actif" if client["actif"] else "suspendu (actif: false)"
            secret = "présent" if client["secret_jeton"] in self.secrets else "absent"
            dire("[%s] %s : %s ; secret %s %s ; %d post(s) au calendrier, %d paru(s)."
                 % (slug, client.get("nom", slug), etat, client["secret_jeton"], secret, len(calendrier), len(publies)))
            if self.args.date:
                post = post_du(calendrier, self.args.date)
                if post is None:
                    dire("[%s] aucun post daté du %s." % (slug, self.args.date))
                else:
                    dire("[%s] post du %s : %s." % (slug, post["date"], description(post, client)))
                    dire("[%s] appels prévus : %s." % (slug, self.appels_prevus(client, post)))
                continue
            choix = choisir_post(client, calendrier, publies, maintenant)
            publiable = client["actif"] and not commun.est_exemple(slug)
            if choix and publiable:
                post, quand, attente = choix
                moment = "maintenant" if attente <= 0 else "après %d min d'attente (heure exacte)" % round(attente / 60)
                dire("[%s] serait publié %s : post du %s, %s." % (slug, moment, post["date"], description(post, client)))
                dire("[%s] appels prévus : %s." % (slug, self.appels_prevus(client, post)))
                if secret == "absent":
                    dire("[%s] mais le secret est absent : le post ne partirait pas." % slug)
            else:
                suivant = prochain_post(client, calendrier, publies, maintenant)
                if suivant:
                    dire("[%s] rien à publier maintenant. Prochain post : %s à %s (%s)%s."
                         % (slug, suivant["date"], commun.heure_du_post(suivant, client), client["fuseau"],
                            "" if publiable else ", non publié tant que le client est suspendu"))
                else:
                    dire("[%s] rien à publier : aucun post à venir." % slug)
        demandes = sorted(glob.glob(os.path.join(self.racine, "clients", "*", "demandes", "*.json")))
        for chemin in demandes:
            dire("Demande en attente : %s" % os.path.relpath(chemin, self.racine))
        return 0

    def appels_prevus(self, client, post):
        appels = ["lecture des 10 derniers posts"]
        if post.get("type") == "carrousel":
            appels.append("%d conteneurs d'image" % commun.nombre_images(post))
            appels.append("1 conteneur CAROUSEL")
        elif post.get("type") == "reel":
            appels.append("1 conteneur REELS")
        else:
            appels.append("1 conteneur d'image")
        appels.append("attente du statut FINISHED")
        appels.append("publication")
        if str(post.get("premier_commentaire") or "").strip():
            appels.append("premier commentaire")
        if client.get("story_auto") and post.get("story_url"):
            appels.append("story")
        return ", ".join(appels)

    # ------------------------------------------------------------ déroulé

    def executer(self):
        args = self.args
        dire("Passage du %s." % commun.heure_locale(self.temps.maintenant(), str(self.config.get("fuseau") or "Europe/Paris")))
        if args.simulation:
            return self.simuler()
        self.synchroniser()
        if args.date and args.publier_vraiment:
            dire("Publication forcée du post du %s pour %s." % (args.date, args.client))
            self.publier_client(args.client, args.date, force=True)
        elif args.date or args.a_blanc:
            self.tests_manuels()
        else:
            self.traiter_demandes()
            if not args.demandes_seulement:
                self.publier_dus()
                self.veiller()
        self.ecrire_etat_md()
        if self.bilan:
            commun.resumer("### Passage du %s" % iso(self.temps.maintenant()))
            for ligne in self.bilan:
                commun.resumer(ligne)
        if self.echecs:
            dire("Passage terminé : %d échec(s), signalé(s) par ticket et notés au journal." % self.echecs)
        else:
            dire("Passage terminé.")
        # Le passage ne finit en erreur que si l'alerte normale n'a pas pu partir (pas de ticket)
        # ou si l'état n'a pas pu être enregistré : l'e-mail d'échec de GitHub sert alors de secours.
        return 1 if (self.sans_alerte or self.soucis_git) else 0


# ---------------------------------------------------------------- arguments

def lire_arguments(argv):
    analyseur = argparse.ArgumentParser(description="Publication Instagram automatique (multi-clients).")
    analyseur.add_argument("--simulation", action="store_true", help="aucun appel réseau, aucun fichier modifié")
    analyseur.add_argument("--a-blanc", dest="a_blanc", action="store_true", help="crée les conteneurs sans publier")
    analyseur.add_argument("--client", help="slug du client")
    analyseur.add_argument("--date", help="date du post à forcer (AAAA-MM-JJ)")
    analyseur.add_argument("--publier-vraiment", dest="publier_vraiment", action="store_true",
                           help="avec --date : publie réellement le post de cette date")
    analyseur.add_argument("--maintenant", help="heure simulée du passage (ISO 8601, UTC si sans fuseau)")
    analyseur.add_argument("--demandes-seulement", dest="demandes_seulement", action="store_true",
                           help="ne traite que les demandes par fichier")
    analyseur.add_argument("--pousser", action="store_true", help="commit et push après chaque client")
    analyseur.add_argument("--racine", help="racine du dépôt (par défaut : le dossier parent de scripts/)")
    analyseur.add_argument("--depuis-workflow", dest="depuis_workflow", action="store_true",
                           help="lit EVENEMENT, ENTREE_CLIENT, ENTREE_DATE et ENTREE_MODE (GitHub Actions)")
    return analyseur.parse_args(argv)


def appliquer_workflow(args):
    """Traduit le déclencheur du workflow en options. Les entrées manuelles sont contrôlées."""
    evenement = os.environ.get("EVENEMENT", "")
    args.pousser = True
    if evenement == "push":
        args.demandes_seulement = True
    elif evenement == "workflow_dispatch":
        client = os.environ.get("ENTREE_CLIENT", "").strip()
        date = os.environ.get("ENTREE_DATE", "").strip()
        mode = os.environ.get("ENTREE_MODE", "").strip() or "simulation"
        if client and not commun.MOTIF_SLUG.match(client):
            raise ErreurDonnees("entrée « client » invalide")
        if date and not commun.MOTIF_DATE.match(date):
            raise ErreurDonnees("entrée « date » invalide (AAAA-MM-JJ attendu)")
        if mode not in ("simulation", "a-blanc", "reel"):
            raise ErreurDonnees("entrée « mode » invalide")
        args.client = client or None
        args.date = date or None
        args.simulation = mode == "simulation"
        args.a_blanc = mode == "a-blanc"
        args.publier_vraiment = mode == "reel" and bool(date)


def principal(argv=None, temps=None):
    args = lire_arguments(argv)
    try:
        if args.depuis_workflow:
            appliquer_workflow(args)
        if args.date and not commun.MOTIF_DATE.match(args.date):
            raise ErreurDonnees("--date : AAAA-MM-JJ attendu")
        if args.client and not commun.MOTIF_SLUG.match(args.client):
            raise ErreurDonnees("--client : slug invalide")
        if args.date and not args.client:
            raise ErreurDonnees("une date forcée demande aussi un client")
        if args.publier_vraiment and not args.date:
            raise ErreurDonnees("--publier-vraiment ne s'emploie qu'avec --date et --client")
        if args.simulation:
            args.pousser = False
        if temps is None:
            temps = Temps(commun.lire_instant(args.maintenant)) if args.maintenant else Temps()
        racine = os.path.abspath(args.racine or commun.racine_depot())
        passage = Passage(racine, args, temps)
        return passage.executer()
    except ErreurDonnees as e:
        signaler_erreur(str(e))
        return 2
    except Exception as e:  # jamais de trace brute : tout ce qui sort est masqué
        commun.signaler_imprevu("passage", e)
        return 1


if __name__ == "__main__":
    sys.exit(principal())
