#!/usr/bin/env python3
"""Contrôle des clients, des calendriers et des images du dépôt.

Lancé par .github/workflows/verifier.yml à chaque push et pull request qui touche clients/.
Aucun secret, aucun appel réseau, bibliothèque standard uniquement.
Code de retour 1 si une erreur est trouvée, 0 sinon (les avertissements ne bloquent pas).

  python3 scripts/verifier.py                 tous les clients
  python3 scripts/verifier.py --client slug   un seul client
"""

import argparse
import os
import re
import sys
import urllib.parse
from datetime import date as Date
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import commun  # noqa: E402
from commun import ErreurDonnees  # noqa: E402

POIDS_MAX = 8 * 1024 * 1024
FORMAT_POST = (1080, 1350)
FORMAT_STORY = (1080, 1920)
LEGENDE_MAX = 2200
ALT_MAX = 1000
HASHTAGS_MAX = 30
TYPES = ("image", "carrousel", "reel")
CLES_CLIENT = {
    "slug": str, "nom": str, "actif": bool, "ig_user_id": str, "secret_jeton": str, "fuseau": str,
    "heure_defaut": str, "plage_publication": list, "rattrapage_heures": (int, float),
    "location_id": str, "story_auto": bool, "alt_text": bool,
}
MOTIF_HASHTAG = re.compile(r"#\w+")


def dimensions_jpeg(chemin):
    """Lit (largeur, hauteur) d'un JPEG dans son marqueur SOF, sans bibliothèque externe."""
    with open(chemin, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            raise ValueError("ce n'est pas un fichier JPEG")
        while True:
            octet = f.read(1)
            if not octet:
                raise ValueError("dimensions introuvables (fichier tronqué)")
            if octet != b"\xff":
                continue
            marqueur = f.read(1)
            while marqueur == b"\xff":
                marqueur = f.read(1)
            if not marqueur:
                raise ValueError("dimensions introuvables (fichier tronqué)")
            code = marqueur[0]
            if code in (0x00, 0x01) or 0xD0 <= code <= 0xD8:
                continue  # marqueurs sans longueur
            if code in (0xD9, 0xDA):
                raise ValueError("dimensions introuvables (aucun marqueur SOF)")
            taille = f.read(2)
            if len(taille) < 2:
                raise ValueError("dimensions introuvables (fichier tronqué)")
            longueur = int.from_bytes(taille, "big")
            if 0xC0 <= code <= 0xCF and code not in (0xC4, 0xC8, 0xCC):
                bloc = f.read(5)
                if len(bloc) < 5:
                    raise ValueError("dimensions introuvables (fichier tronqué)")
                return int.from_bytes(bloc[3:5], "big"), int.from_bytes(bloc[1:3], "big")
            f.seek(max(longueur - 2, 0), 1)


class Rapport:
    def __init__(self):
        self.erreurs = []
        self.avertissements = []

    def erreur(self, fichier, message):
        self.erreurs.append((fichier, message))

    def avertissement(self, fichier, message):
        self.avertissements.append((fichier, message))


class Verification:
    def __init__(self, racine, rapport):
        self.racine = racine
        self.rapport = rapport
        self.config = commun.charger_config(racine)
        self.prefixe = "https://raw.githubusercontent.com/%s/%s/" % (self.config["depot"], self.config["branche"])
        self.images_vues = {}

    # ------------------------------------------------------------ config.json

    def config_json(self):
        fichier = "config.json"
        try:
            lu = commun.lire_json(os.path.join(self.racine, fichier))
        except ErreurDonnees as e:
            self.rapport.erreur(fichier, str(e))
            return
        if not isinstance(lu, dict):
            self.rapport.erreur(fichier, "fichier absent ou qui n'est pas un objet JSON")
            return
        if not re.match(r"^[A-Za-z0-9-]{1,39}$", str(lu.get("mention", ""))):
            self.rapport.erreur(fichier, "« mention » doit être un nom de compte GitHub, sans arobase")
        if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", str(lu.get("depot", ""))):
            self.rapport.erreur(fichier, "« depot » doit avoir la forme proprietaire/depot")
        courant = os.environ.get("GITHUB_REPOSITORY", "")
        if courant and os.environ.get("GITHUB_EVENT_NAME") == "push" and lu.get("depot") != courant:
            self.rapport.avertissement(fichier, "« depot » (%s) n'est pas le dépôt courant (%s) : les adresses "
                                       "d'images ne seront pas contrôlées" % (lu.get("depot"), courant))

    # ------------------------------------------------------------ images

    def image(self, fichier, url, attendu, quoi):
        """Contrôle une adresse d'image : fichier présent, JPEG, dimensions, poids."""
        if not isinstance(url, str) or not url.strip():
            self.rapport.erreur(fichier, "%s : adresse vide" % quoi)
            return
        if not url.startswith("https://"):
            self.rapport.erreur(fichier, "%s : l'adresse doit commencer par https://" % quoi)
            return
        if not url.startswith(self.prefixe):
            self.rapport.avertissement(fichier, "%s : adresse hors du dépôt, non contrôlée (%s)" % (quoi, url[:120]))
            return
        relatif = urllib.parse.unquote(url[len(self.prefixe):].split("?")[0])
        if ".." in relatif.split("/") or relatif.startswith("/"):
            self.rapport.erreur(fichier, "%s : chemin invalide" % quoi)
            return
        chemin = os.path.join(self.racine, *relatif.split("/"))
        if not os.path.isfile(chemin):
            self.rapport.erreur(fichier, "%s : fichier absent du dépôt (%s)" % (quoi, relatif))
            return
        cle = (relatif, attendu)
        if cle in self.images_vues:
            return
        self.images_vues[cle] = True
        if not relatif.lower().endswith((".jpg", ".jpeg")):
            self.rapport.erreur(relatif, "%s : le fichier doit être un JPEG (.jpg)" % quoi)
        poids = os.path.getsize(chemin)
        if poids >= POIDS_MAX:
            self.rapport.erreur(relatif, "%s : %.1f Mo, la limite est de 8 Mo" % (quoi, poids / 1048576))
        try:
            dimensions = dimensions_jpeg(chemin)
        except (ValueError, OSError) as e:
            self.rapport.erreur(relatif, "%s : %s" % (quoi, e))
            return
        if dimensions != attendu:
            self.rapport.erreur(relatif, "%s : %d x %d pixels, attendu %d x %d"
                                % (quoi, dimensions[0], dimensions[1], attendu[0], attendu[1]))

    # ------------------------------------------------------------ client.json

    def client_json(self, slug):
        fichier = "clients/%s/client.json" % slug
        if not commun.MOTIF_SLUG.match(slug):
            self.rapport.erreur(fichier, "nom de dossier invalide : minuscules, chiffres et tirets seulement")
        try:
            lu = commun.lire_json(os.path.join(self.racine, "clients", slug, "client.json"))
        except ErreurDonnees as e:
            self.rapport.erreur(fichier, str(e))
            return None
        if not isinstance(lu, dict):
            self.rapport.erreur(fichier, "un objet JSON est attendu")
            return None
        complet = True
        for cle, genre in CLES_CLIENT.items():
            if cle not in lu:
                self.rapport.erreur(fichier, "clé manquante : %s" % cle)
                complet = False
            elif not isinstance(lu[cle], genre) or (genre is not bool and isinstance(lu[cle], bool)):
                self.rapport.erreur(fichier, "clé %s : type inattendu" % cle)
                complet = False
        if not complet:
            return None
        if lu["slug"] != slug:
            self.rapport.erreur(fichier, "« slug » (%s) doit être le nom du dossier (%s)" % (lu["slug"], slug))
        if not lu["nom"].strip():
            self.rapport.erreur(fichier, "« nom » est vide")
        if not lu["ig_user_id"].isdigit():
            self.rapport.erreur(fichier, "« ig_user_id » doit être une suite de chiffres, entre guillemets")
        if not commun.MOTIF_SECRET.match(lu["secret_jeton"]):
            self.rapport.erreur(fichier, "« secret_jeton » doit commencer par IG_TOKEN_ puis majuscules, chiffres ou tirets bas")
        try:
            ZoneInfo(lu["fuseau"])
        except Exception:
            self.rapport.erreur(fichier, "« fuseau » inconnu : %s" % lu["fuseau"])
        if not commun.MOTIF_HEURE.match(lu["heure_defaut"]):
            self.rapport.erreur(fichier, "« heure_defaut » doit avoir la forme HH:MM")
        plage = lu["plage_publication"]
        if len(plage) != 2 or not all(isinstance(h, str) and commun.MOTIF_HEURE.match(h) for h in plage):
            self.rapport.erreur(fichier, "« plage_publication » doit contenir deux heures HH:MM")
        if not 1 <= lu["rattrapage_heures"] <= 72:
            self.rapport.erreur(fichier, "« rattrapage_heures » doit être compris entre 1 et 72")
        if lu["location_id"] and not lu["location_id"].isdigit():
            self.rapport.erreur(fichier, "« location_id » doit être vide ou une suite de chiffres")
        if commun.est_exemple(slug) and lu["actif"]:
            self.rapport.erreur(fichier, "un dossier modèle (tiret bas au début) doit garder « actif » à false")
        return lu

    # ------------------------------------------------------------ calendrier.json

    def calendrier_json(self, slug, client):
        fichier = "clients/%s/calendrier.json" % slug
        chemin = os.path.join(self.racine, "clients", slug, "calendrier.json")
        if not os.path.exists(chemin):
            self.rapport.erreur(fichier, "fichier absent (une liste vide [] convient pour commencer)")
            return
        try:
            posts = commun.lire_json(chemin)
        except ErreurDonnees:
            self.rapport.erreur(fichier, "JSON invalide : le fichier ne peut pas être lu")
            return
        if not isinstance(posts, list):
            self.rapport.erreur(fichier, "une liste de posts est attendue")
            return
        dates, identifiants, debuts = [], {}, {}
        dossier_images = "clients/%s/images/" % slug
        for rang, post in enumerate(posts, 1):
            if not isinstance(post, dict):
                self.rapport.erreur(fichier, "entrée n° %d : un objet est attendu" % rang)
                continue
            date = post.get("date")
            nom = "post du %s" % date if isinstance(date, str) else "entrée n° %d" % rang
            valide = False
            if isinstance(date, str) and commun.MOTIF_DATE.match(date):
                try:
                    Date.fromisoformat(date)
                    valide = True
                except ValueError:
                    pass
            if not valide:
                self.rapport.erreur(fichier, "%s : date invalide (AAAA-MM-JJ attendu)" % nom)
            else:
                dates.append(date)
            heure = post.get("heure")
            if heure not in (None, "") and not (isinstance(heure, str) and commun.MOTIF_HEURE.match(heure)):
                self.rapport.erreur(fichier, "%s : heure invalide (HH:MM attendu)" % nom)

            genre = post.get("type")
            if genre not in TYPES:
                self.rapport.erreur(fichier, "%s : type inconnu (%s). Valeurs possibles : image, carrousel, reel" % (nom, genre))

            legende = post.get("legende")
            if not isinstance(legende, str):
                self.rapport.erreur(fichier, "%s : légende absente" % nom)
                legende = ""
            if len(legende) > LEGENDE_MAX:
                self.rapport.erreur(fichier, "%s : légende de %d caractères, la limite est de %d" % (nom, len(legende), LEGENDE_MAX))
            if not legende.strip():
                self.rapport.avertissement(fichier, "%s : légende vide, l'anti-doublon par la légende ne joue pas" % nom)
            if len(MOTIF_HASHTAG.findall(legende)) > HASHTAGS_MAX:
                self.rapport.erreur(fichier, "%s : plus de %d hashtags dans la légende" % (nom, HASHTAGS_MAX))
            debut = commun.debut_legende(legende)
            if debut:
                if debut in debuts:
                    self.rapport.erreur(fichier, "%s : la légende commence comme celle du %s (80 premiers caractères "
                                        "identiques). L'anti-doublon bloquerait ce post." % (nom, debuts[debut]))
                else:
                    debuts[debut] = date

            alt = post.get("alt_text")
            if alt not in (None, ""):
                if not isinstance(alt, str):
                    self.rapport.erreur(fichier, "%s : alt_text doit être un texte" % nom)
                elif len(alt) > ALT_MAX:
                    self.rapport.erreur(fichier, "%s : texte alternatif de %d caractères, la limite est de %d" % (nom, len(alt), ALT_MAX))

            commentaire = post.get("premier_commentaire")
            if commentaire not in (None, ""):
                if not isinstance(commentaire, str):
                    self.rapport.erreur(fichier, "%s : premier_commentaire doit être un texte" % nom)
                else:
                    if len(MOTIF_HASHTAG.findall(commentaire)) > HASHTAGS_MAX:
                        self.rapport.erreur(fichier, "%s : plus de %d hashtags dans le premier commentaire" % (nom, HASHTAGS_MAX))
                    if len(commentaire) > LEGENDE_MAX:
                        self.rapport.erreur(fichier, "%s : premier commentaire de plus de %d caractères" % (nom, LEGENDE_MAX))

            identifiant = post.get("id")
            if identifiant:
                if identifiant in identifiants:
                    self.rapport.avertissement(fichier, "%s : identifiant %s déjà utilisé par le post du %s" % (nom, identifiant, identifiants[identifiant]))
                identifiants[identifiant] = date

            lieu = post.get("location_id")
            if lieu not in (None, "") and not (isinstance(lieu, str) and lieu.isdigit()):
                self.rapport.erreur(fichier, "%s : location_id doit être vide ou une suite de chiffres, entre guillemets" % nom)

            urls = []
            if genre == "carrousel":
                images = post.get("images")
                if not isinstance(images, list) or not 2 <= len(images) <= 20:
                    self.rapport.erreur(fichier, "%s : un carrousel demande 2 à 20 images (%s trouvées)"
                                        % (nom, len(images) if isinstance(images, list) else 0))
                else:
                    urls = list(images)
                    if post.get("image_url") != images[0]:
                        self.rapport.avertissement(fichier, "%s : image_url devrait être la première image du carrousel" % nom)
                    if len(set(map(str, images))) != len(images):
                        self.rapport.avertissement(fichier, "%s : une même image figure deux fois dans le carrousel" % nom)
            elif genre == "image":
                if not post.get("image_url"):
                    self.rapport.erreur(fichier, "%s : image_url manquant" % nom)
                else:
                    urls = [post["image_url"]]
                images = post.get("images")
                if images not in (None, []) and images != [post.get("image_url")]:
                    self.rapport.avertissement(fichier, "%s : « images » est ignoré pour un post de type image" % nom)
            elif genre == "reel":
                self.rapport.avertissement(fichier, "%s : type reel expérimental, jamais testé en réel" % nom)
                if not isinstance(post.get("video_url"), str) or not post["video_url"].startswith("https://"):
                    self.rapport.erreur(fichier, "%s : video_url manquant ou invalide" % nom)
            for numero, url in enumerate(urls, 1):
                quoi = "%s, image %d" % (nom, numero)
                self.image(fichier, url, FORMAT_POST, quoi)
                if isinstance(url, str) and url.startswith(self.prefixe) and not url[len(self.prefixe):].startswith(dossier_images):
                    self.rapport.avertissement(fichier, "%s : l'image n'est pas rangée dans %s" % (quoi, dossier_images))
            if post.get("story_url"):
                self.image(fichier, post["story_url"], FORMAT_STORY, "%s, story" % nom)

        if len(set(dates)) != len(dates):
            doubles = sorted({d for d in dates if dates.count(d) > 1})
            self.rapport.erreur(fichier, "un seul post par date : %s en double" % ", ".join(doubles))
        if dates != sorted(dates):
            self.rapport.erreur(fichier, "les posts doivent être rangés par date croissante")
        if client and client.get("actif") and not posts:
            self.rapport.avertissement(fichier, "client actif mais calendrier vide")

    def etat(self, slug):
        """Les fichiers d'état écrits par le robot doivent rester lisibles."""
        for nom, genre in (("publies.json", list), ("journal.json", list), ("suivi.json", dict)):
            fichier = "clients/%s/etat/%s" % (slug, nom)
            try:
                lu = commun.lire_json(os.path.join(self.racine, "clients", slug, "etat", nom))
            except ErreurDonnees:
                self.rapport.erreur(fichier, "JSON invalide (fichier écrit par le robot, à ne pas modifier à la main)")
                continue
            if lu is not None and not isinstance(lu, genre):
                self.rapport.erreur(fichier, "contenu inattendu (fichier écrit par le robot, à ne pas modifier à la main)")

    # ------------------------------------------------------------ ensemble

    def tout(self, seul=None):
        self.config_json()
        dossier = os.path.join(self.racine, "clients")
        slugs = sorted(d for d in os.listdir(dossier) if os.path.isdir(os.path.join(dossier, d))) if os.path.isdir(dossier) else []
        if seul:
            if seul not in slugs:
                self.rapport.erreur("clients/%s" % seul, "dossier introuvable")
            slugs = [s for s in slugs if s == seul]
        comptes, secrets = {}, {}
        for slug in slugs:
            if not os.path.exists(os.path.join(dossier, slug, "client.json")):
                self.rapport.erreur("clients/%s" % slug, "client.json manquant")
                continue
            client = self.client_json(slug)
            self.calendrier_json(slug, client)
            self.etat(slug)
            if client and not commun.est_exemple(slug):
                if client["ig_user_id"] in comptes:
                    self.rapport.erreur("clients/%s/client.json" % slug, "même ig_user_id que le client %s : "
                                        "un compte Instagram ne doit appartenir qu'à un seul dossier" % comptes[client["ig_user_id"]])
                comptes[client["ig_user_id"]] = slug
                if client["secret_jeton"] in secrets:
                    self.rapport.avertissement("clients/%s/client.json" % slug, "même secret_jeton que le client %s" % secrets[client["secret_jeton"]])
                secrets[client["secret_jeton"]] = slug
        return slugs


def afficher(rapport, slugs):
    en_actions = os.environ.get("GITHUB_ACTIONS") == "true"

    def ligne(genre, fichier, message):
        message = re.sub(r"\s+", " ", commun.masquer(message))
        if en_actions:
            print("::%s file=%s::%s" % (genre, fichier.replace(",", "%2C"), message.replace("%", "%25")))
        else:
            print("%s  %s : %s" % ("ERREUR       " if genre == "error" else "AVERTISSEMENT", fichier, message))

    for fichier, message in rapport.avertissements:
        ligne("warning", fichier, message)
    for fichier, message in rapport.erreurs:
        ligne("error", fichier, message)
    print("%d client(s) contrôlé(s) : %d erreur(s), %d avertissement(s)."
          % (len(slugs), len(rapport.erreurs), len(rapport.avertissements)))
    commun.resumer("### Contrôle des calendriers")
    commun.resumer("%d client(s), %d erreur(s), %d avertissement(s)." % (len(slugs), len(rapport.erreurs), len(rapport.avertissements)))
    for fichier, message in rapport.erreurs:
        commun.resumer("- Erreur, `%s` : %s" % (fichier, message))


def principal(argv=None):
    analyseur = argparse.ArgumentParser(description="Contrôle des calendriers et des images.")
    analyseur.add_argument("--client", help="slug du seul client à contrôler")
    analyseur.add_argument("--racine", help="racine du dépôt")
    args = analyseur.parse_args(argv)
    racine = os.path.abspath(args.racine or commun.racine_depot())
    rapport = Rapport()
    slugs = Verification(racine, rapport).tout(args.client)
    afficher(rapport, slugs)
    return 1 if rapport.erreurs else 0


if __name__ == "__main__":
    sys.exit(principal())
