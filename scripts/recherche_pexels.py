#!/usr/bin/env python3
"""Recherche de photos sur Pexels, à la demande.

Lancé par .github/workflows/recherche-photos.yml à chaque push de recherches/demandes/*.json.

Demande :   {"id": "plages-hiver", "requetes": [{"q": "plage hiver", "orientation": "portrait", "par_page": 15}]}
Résultat :  recherches/resultats/<id>.json, puis la demande est supprimée du dépôt.

La clé vient du secret PEXELS_API_KEY. Sans clé, le résultat contient un message clair et
le passage n'échoue pas. Bibliothèque standard uniquement. NON TESTÉ EN RÉEL (aucune clé ici).
"""

import argparse
import glob
import json
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import commun  # noqa: E402
from commun import ErreurAPI, ErreurDonnees, ErreurGit, Temps, avertir, dire, iso, signaler_erreur  # noqa: E402

MOTIF_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
ORIENTATIONS = ("portrait", "landscape", "square")
REQUETES_MAX = 10
DEMANDES_MAX = 5
PAR_PAGE_MAX = 80


def api_pexels():
    return (os.environ.get("PEXELS_API_BASE") or "https://api.pexels.com").rstrip("/")


def chercher(cle, requete, temps):
    """Une recherche. Renvoie un dict prêt à écrire (jamais d'exception)."""
    bilan = {"q": "", "orientation": "", "page": 1, "par_page": 15, "succes": False, "message": "", "total": 0, "photos": []}
    if not isinstance(requete, dict) or not str(requete.get("q") or "").strip():
        bilan["message"] = "requête sans champ q"
        return bilan
    bilan["q"] = str(requete["q"]).strip()[:200]
    orientation = str(requete.get("orientation") or "").strip().lower()
    if orientation and orientation not in ORIENTATIONS:
        bilan["message"] = "orientation inconnue (portrait, landscape ou square)"
        return bilan
    bilan["orientation"] = orientation
    try:
        bilan["par_page"] = min(max(int(requete.get("par_page", 15)), 1), PAR_PAGE_MAX)
        bilan["page"] = max(int(requete.get("page", 1)), 1)
    except (TypeError, ValueError):
        bilan["message"] = "par_page et page doivent être des nombres"
        return bilan
    parametres = {"query": bilan["q"], "per_page": bilan["par_page"], "page": bilan["page"], "locale": "fr-FR"}
    if orientation:
        parametres["orientation"] = orientation
    url = "%s/v1/search?%s" % (api_pexels(), urllib.parse.urlencode(parametres))
    for essai in range(2):
        try:
            statut, texte, _ = commun.requete_http("GET", url, {"Authorization": cle}, delai=30)
        except ErreurAPI as e:
            bilan["message"] = "Pexels ne répond pas (%s)" % e
            temps.attendre(5)
            continue
        if statut in (401, 403):
            bilan["message"] = "clé Pexels refusée (HTTP %d) : vérifier le secret PEXELS_API_KEY" % statut
            return bilan
        if statut == 429:
            bilan["message"] = "limite de requêtes Pexels atteinte, réessayer dans une heure"
            return bilan
        if statut >= 500:
            bilan["message"] = "erreur Pexels (HTTP %d)" % statut
            temps.attendre(5)
            continue
        try:
            donnees = json.loads(texte)
        except ValueError:
            donnees = None
        if statut != 200 or not isinstance(donnees, dict):
            bilan["message"] = "réponse Pexels inattendue (HTTP %d)" % statut
            return bilan
        for photo in donnees.get("photos") or []:
            if not isinstance(photo, dict):
                continue
            source = photo.get("src") if isinstance(photo.get("src"), dict) else {}
            bilan["photos"].append({
                "id": photo.get("id"),
                "page": photo.get("url", ""),
                "photographe": photo.get("photographer", ""),
                "largeur": photo.get("width", 0),
                "hauteur": photo.get("height", 0),
                "src_original": source.get("original", ""),
                "alt": photo.get("alt", ""),
            })
        bilan["total"] = donnees.get("total_results", len(bilan["photos"]))
        bilan["succes"] = True
        bilan["message"] = ""
        return bilan
    return bilan


def traiter(racine, chemin, cle, temps):
    """Traite une demande. Renvoie (identifiant, chemin du résultat)."""
    nom = re.sub(r"[^a-z0-9_-]", "-", os.path.basename(chemin)[:-5].lower()).strip("-")[:64] or "demande"
    resultat = {"id": nom, "fait_le": iso(temps.maintenant()), "succes": False, "message": "", "requetes": []}
    try:
        demande = commun.lire_json(chemin)
    except ErreurDonnees:
        demande = None
    if not isinstance(demande, dict):
        resultat["message"] = "demande illisible : un objet JSON avec id et requetes est attendu"
    else:
        identifiant = str(demande.get("id") or nom)
        requetes = demande.get("requetes")
        if not MOTIF_ID.match(identifiant):
            resultat["message"] = "id invalide : minuscules, chiffres, tirets et tirets bas, 64 caractères au plus"
        elif not isinstance(requetes, list) or not requetes:
            resultat["id"] = identifiant
            resultat["message"] = "aucune requête dans la demande"
        elif not cle:
            resultat["id"] = identifiant
            resultat["message"] = ("Recherche impossible : le secret PEXELS_API_KEY n'existe pas dans ce dépôt. "
                                   "Voir INSTALLATION.md, étape 3, puis redéposer la demande.")
        else:
            resultat["id"] = identifiant
            if len(requetes) > REQUETES_MAX:
                resultat["message"] = "%d requêtes demandées, %d traitées" % (len(requetes), REQUETES_MAX)
            for requete in requetes[:REQUETES_MAX]:
                resultat["requetes"].append(chercher(cle, requete, temps))
            resultat["succes"] = all(r["succes"] for r in resultat["requetes"])
            if not resultat["succes"] and not resultat["message"]:
                resultat["message"] = "au moins une requête a échoué, voir le détail"
    sortie = os.path.join(racine, "recherches", "resultats", resultat["id"] + ".json")
    commun.ecrire_json(sortie, resultat)
    os.remove(chemin)
    return resultat, sortie


def principal(argv=None, temps=None):
    analyseur = argparse.ArgumentParser(description="Recherche de photos Pexels à la demande.")
    analyseur.add_argument("--pousser", action="store_true", help="commit et push des résultats")
    analyseur.add_argument("--racine", help="racine du dépôt")
    args = analyseur.parse_args(argv)
    racine = os.path.abspath(args.racine or commun.racine_depot())
    temps = temps or Temps()
    config = commun.charger_config(racine)
    cle = os.environ.get("PEXELS_API_KEY", "").strip()
    commun.declarer_secret(cle)
    if not cle:
        avertir("Secret PEXELS_API_KEY absent : les demandes reçoivent un message d'explication.")
    if args.pousser:
        try:
            commun.synchroniser(racine, config["branche"])
        except ErreurGit as e:
            avertir("Synchronisation du dépôt impossible (%s)." % e)
    demandes = sorted(glob.glob(os.path.join(racine, "recherches", "demandes", "*.json")))
    if not demandes:
        dire("Aucune demande de recherche en attente.")
        return 0
    code = 0
    for chemin in demandes[:DEMANDES_MAX]:
        relatif = os.path.relpath(chemin, racine)
        resultat, sortie = traiter(racine, chemin, cle, temps)
        photos = sum(len(r["photos"]) for r in resultat["requetes"])
        dire("Recherche %s : %d photo(s)%s" % (resultat["id"], photos,
                                              (" ; " + resultat["message"]) if resultat["message"] else ""))
        commun.resumer("- Recherche `%s` : %d photo(s) %s" % (resultat["id"], photos, resultat["message"]))
        if args.pousser:
            try:
                commun.enregistrer(racine, [relatif, os.path.relpath(sortie, racine)],
                                   "Recherche photos : %s (%d photo(s))" % (resultat["id"], photos),
                                   temps, config["branche"])
            except ErreurGit as e:
                signaler_erreur("Résultat non enregistré dans le dépôt : %s" % e)
                code = 1
    return code


def lancer():
    try:
        return principal()
    except Exception as e:  # jamais de trace brute : tout ce qui sort est masqué
        commun.signaler_imprevu("recherche de photos", e)
        return 1


if __name__ == "__main__":
    sys.exit(lancer())
