#!/usr/bin/env python3
"""Renouvellement des jetons Instagram de tous les clients.

Lancé par .github/workflows/renouveler-jetons.yml le 1er et le 15 du mois, ou à la main.
Pour chaque client dont le secret existe :
  1. GET /refresh_access_token (le jeton doit avoir au moins 24 h ; le nouveau vaut 60 jours) ;
  2. vérification du nouveau jeton par /me (le compte doit être celui de client.json) ;
  3. mise à jour du secret du dépôt avec « gh secret set », GH_TOKEN = secret GH_PAT_SECRETS.

Un jeton n'est jamais affiché, ni écrit dans un fichier, ni passé sur une ligne de commande :
la valeur est donnée à gh par son entrée standard.
Chaque passage écrit une ligne datée dans etat/jetons.json (sans aucun jeton).
"""

import argparse
import os
import subprocess
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import commun  # noqa: E402
from commun import ErreurAPI, ErreurDonnees, ErreurGit, Instagram, Temps, Tickets, avertir, dire, iso, signaler_erreur  # noqa: E402

ALERTE_JOURS = 21
HISTORIQUE_MAX = 60
TITRE_RENOUVELLEMENT = "Renouvellement du jeton Instagram en échec"
PREFIXE_GITHUB = "Jeton GitHub GH_PAT_SECRETS"


def lire_expiration(texte):
    """Lit l'en-tête github-authentication-token-expiration (ex. 2027-03-01 00:00:00 UTC)."""
    t = str(texte).strip()
    for motif in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M:%S"):
        try:
            lu = datetime.strptime(t, motif)
        except ValueError:
            continue
        if lu.tzinfo is None:
            lu = lu.replace(tzinfo=commun.UTC)
        return lu.astimezone(commun.UTC)
    return None


def verifier_jeton_github(depot, temps):
    """État du jeton GitHub qui écrit les secrets : absent, refuse, expire_bientot, ok, sans_expiration, inconnu."""
    jeton = os.environ.get("GH_TOKEN", "").strip()
    if not jeton:
        return {"etat": "absent"}
    commun.declarer_secret(jeton)
    api = (os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
    try:
        statut, _, entetes = commun.requete_http(
            "GET", "%s/repos/%s" % (api, depot),
            {"Authorization": "Bearer " + jeton, "Accept": "application/vnd.github+json",
             "X-GitHub-Api-Version": "2022-11-28"}, delai=30)
    except ErreurAPI as e:
        return {"etat": "inconnu", "message": str(e)}
    if statut in (401, 403, 404):
        return {"etat": "refuse", "message": "HTTP %d" % statut}
    if not 200 <= statut < 300:
        return {"etat": "inconnu", "message": "HTTP %d" % statut}
    expiration = lire_expiration(entetes.get("github-authentication-token-expiration", ""))
    if expiration is None:
        return {"etat": "sans_expiration"}
    jours = (expiration - temps.maintenant()).days
    return {"etat": "expire_bientot" if jours < ALERTE_JOURS else "ok",
            "expire_le": expiration.strftime("%Y-%m-%d"), "jours": jours}


def ecrire_secret(nom, valeur, depot):
    """Met à jour un secret du dépôt avec gh. La valeur passe par l'entrée standard."""
    environnement = dict(os.environ)
    environnement.pop("SECRETS_JSON", None)
    environnement["GH_PROMPT_DISABLED"] = "1"
    environnement["GH_NO_UPDATE_NOTIFIER"] = "1"
    try:
        resultat = subprocess.run(["gh", "secret", "set", nom, "--repo", depot], input=valeur, text=True,
                                  capture_output=True, env=environnement, timeout=120)
    except FileNotFoundError:
        return "commande gh introuvable"
    except subprocess.TimeoutExpired:
        return "gh n'a pas répondu en 120 s"
    if resultat.returncode != 0:
        return commun.masquer((resultat.stderr or resultat.stdout or "code %d" % resultat.returncode).strip())[:300]
    return ""


def renouveler_client(client, jeton, config, depot, temps):
    """Renvoie un dict : resultat (ok ou echec), message, jeton_actuel_valide, valable_jusqu_au."""
    slug = client["slug"]
    ig = Instagram(config["api_base"], client["ig_user_id"], jeton, temps,
                   noter=lambda message: dire("[%s] %s" % (slug, message)))
    ig.delais = commun.DELAIS_ACCESSOIRE
    try:
        nouveau, duree = ig.renouveler()
    except ErreurAPI as e:
        try:
            ig.moi()
            valide = True
        except ErreurAPI:
            valide = False
        return {"resultat": "echec", "message": str(e), "jeton_actuel_valide": valide}
    neuf = Instagram(config["api_base"], client["ig_user_id"], nouveau, temps)
    neuf.delais = commun.DELAIS_ACCESSOIRE
    try:
        moi = neuf.moi()
    except ErreurAPI as e:
        return {"resultat": "echec", "message": "le nouveau jeton ne répond pas (%s) ; l'ancien secret est conservé" % e,
                "jeton_actuel_valide": True}
    if str(moi.get("user_id") or "") != client["ig_user_id"]:
        return {"resultat": "echec", "jeton_actuel_valide": True,
                "message": "le jeton renouvelé appartient au compte @%s, pas à celui de client.json ; secret inchangé"
                % moi.get("username", "?")}
    souci = ecrire_secret(client["secret_jeton"], nouveau, depot)
    if souci:
        return {"resultat": "echec", "jeton_actuel_valide": True, "secret_non_ecrit": True,
                "message": "jeton renouvelé, mais le secret %s n'a pas pu être mis à jour (%s)" % (client["secret_jeton"], souci)}
    bilan = {"resultat": "ok", "message": "", "compte": str(moi.get("username") or "")}
    if duree > 0:
        bilan["valable_jusqu_au"] = (temps.maintenant() + timedelta(seconds=duree)).strftime("%Y-%m-%d")
    return bilan


def recent(fiche, maintenant):
    """Vrai si le dernier renouvellement réussi a moins de 24 heures."""
    if fiche.get("resultat") != "ok" or not fiche.get("dernier_succes"):
        return False
    try:
        return maintenant - commun.lire_instant(fiche["dernier_succes"]) < timedelta(hours=24)
    except ErreurDonnees:
        return False


def principal(argv=None, temps=None):
    analyseur = argparse.ArgumentParser(description="Renouvellement des jetons Instagram.")
    analyseur.add_argument("--client", help="slug du seul client à traiter")
    analyseur.add_argument("--simulation", action="store_true", help="aucun appel réseau, aucun fichier modifié")
    analyseur.add_argument("--pousser", action="store_true", help="commit et push de etat/jetons.json")
    analyseur.add_argument("--racine", help="racine du dépôt")
    analyseur.add_argument("--maintenant", help="heure simulée (ISO 8601)")
    args = analyseur.parse_args(argv)

    racine = os.path.abspath(args.racine or commun.racine_depot())
    if temps is None:
        temps = Temps(commun.lire_instant(args.maintenant)) if args.maintenant else Temps()
    config = commun.charger_config(racine)
    secrets = commun.charger_secrets()
    depot = os.environ.get("GITHUB_REPOSITORY") or config["depot"]
    nom_depot = depot.split("/")[-1]
    tickets = Tickets(config, actif=not args.simulation)
    maintenant = temps.maintenant()

    clients = []
    for slug in commun.lister_slugs(racine):
        if commun.est_exemple(slug) or (args.client and slug != args.client):
            continue
        try:
            clients.append(commun.charger_client(racine, slug))
        except ErreurDonnees as e:
            avertir("[%s] %s" % (slug, e))
    avec_secret = [c for c in clients if secrets.get(c["secret_jeton"])]

    if args.simulation:
        dire("SIMULATION : aucun appel réseau, aucun fichier modifié.")
        for client in clients:
            present = client in avec_secret
            dire("[%s] secret %s %s : %s." % (client["slug"], client["secret_jeton"],
                                             "présent" if present else "absent",
                                             "serait renouvelé" if present else "ignoré"))
        dire("Jeton GitHub GH_PAT_SECRETS : %s." % ("présent" if os.environ.get("GH_TOKEN") else "absent"))
        return 0

    if args.pousser:
        try:
            commun.synchroniser(racine, config["branche"])
        except ErreurGit as e:
            avertir("Synchronisation du dépôt impossible (%s)." % e)
    chemin = os.path.join(racine, "etat", "jetons.json")
    try:
        etat = commun.lire_json(chemin, {})
    except ErreurDonnees:
        etat = {}
    if not isinstance(etat, dict):
        etat = {}
    etat.setdefault("clients", {})
    etat.setdefault("historique", [])
    echecs = 0

    # 1. Le jeton GitHub qui écrit les secrets.
    github = verifier_jeton_github(depot, temps)
    ancien_github = (etat.get("jeton_github") or {}).get("etat")
    github["verifie_le"] = iso(maintenant)
    etat["jeton_github"] = {k: v for k, v in github.items() if k != "jours"}
    utilisable = github["etat"] in ("ok", "expire_bientot", "sans_expiration", "inconnu")
    if github["etat"] in ("absent", "refuse"):
        if avec_secret:
            echecs += 1
            signaler_erreur("Jeton GitHub GH_PAT_SECRETS %s : aucun jeton Instagram ne peut être renouvelé."
                            % ("absent" if github["etat"] == "absent" else "refusé"))
            tickets.signaler(
                "[%s] %s absent ou refusé" % (nom_depot, PREFIXE_GITHUB),
                "Le robot ne peut pas mettre à jour les secrets du dépôt : le secret `GH_PAT_SECRETS` est %s.\n\n"
                "Conséquence : les jetons Instagram ne sont plus renouvelés. Ils expirent 60 jours après leur dernier renouvellement.\n"
                "À faire : créer un jeton GitHub à portée fine et l'enregistrer dans le secret `GH_PAT_SECRETS` "
                "(voir INSTALLATION.md, étape 2).\n"
                "Ce ticket se ferme seul au prochain renouvellement réussi."
                % ("absent" if github["etat"] == "absent" else "refusé par GitHub (expiré ou sans accès à ce dépôt)"),
                commentaire="Toujours %s au passage du %s." % (github["etat"], maintenant.strftime("%Y-%m-%d")))
        else:
            dire("Jeton GitHub GH_PAT_SECRETS %s, et aucun jeton Instagram à renouveler pour l'instant." % github["etat"])
    elif github["etat"] == "expire_bientot":
        avertir("Le jeton GitHub GH_PAT_SECRETS expire le %s." % github["expire_le"])
        tickets.signaler(
            "[%s] %s : expire le %s" % (nom_depot, PREFIXE_GITHUB, github["expire_le"]),
            "Le jeton GitHub enregistré dans le secret `GH_PAT_SECRETS` expire le %s, dans %d jour(s).\n\n"
            "Après cette date, les jetons Instagram ne seront plus renouvelés.\n"
            "À faire : créer un nouveau jeton à portée fine et remplacer le secret `GH_PAT_SECRETS` "
            "(voir INSTALLATION.md, étape 2).\n"
            "Ce ticket se ferme seul quand le nouveau jeton est en place."
            % (github["expire_le"], max(github.get("jours", 0), 0)))
    else:
        if github["etat"] == "inconnu":
            avertir("Jeton GitHub GH_PAT_SECRETS non vérifié (%s)." % github.get("message", ""))
        elif ancien_github not in (None, "ok", "sans_expiration"):
            tickets.fermer(prefixe="[%s] %s" % (nom_depot, PREFIXE_GITHUB),
                           commentaire="Le jeton GitHub est de nouveau valide : fermeture automatique.")

    # 2. Les jetons Instagram.
    renouveles = 0
    for client in clients:
        slug = client["slug"]
        fiche = dict(etat["clients"].get(slug) or {})
        fiche["dernier_essai"] = iso(maintenant)
        jeton = secrets.get(client["secret_jeton"], "")
        titre = "[%s] %s" % (slug, TITRE_RENOUVELLEMENT)
        if not jeton:
            fiche.update({"resultat": "secret_absent", "message": "secret %s absent du dépôt" % client["secret_jeton"]})
            dire("[%s] secret %s absent : rien à renouveler." % (slug, client["secret_jeton"]))
        elif not utilisable:
            fiche.update({"resultat": "non_tente", "message": "jeton GitHub GH_PAT_SECRETS %s" % github["etat"]})
        elif recent(fiche, maintenant):
            # Instagram refuse de renouveler un jeton de moins de 24 h : inutile d'essayer.
            dire("[%s] jeton déjà renouvelé il y a moins de 24 h : rien à faire." % slug)
        else:
            try:
                bilan = renouveler_client(client, jeton, config, depot, temps)
            except Exception as e:  # un client en panne ne doit jamais bloquer les suivants
                commun.signaler_imprevu("[%s] renouvellement" % slug, e)
                bilan = {"resultat": "echec", "jeton_actuel_valide": True,
                         "message": "erreur imprévue (%s)" % type(e).__name__}
            if bilan["resultat"] == "ok":
                renouveles += 1
                avant = fiche.get("resultat")
                fiche.update({"resultat": "ok", "message": "", "dernier_succes": iso(maintenant),
                              "echecs_consecutifs": 0, "compte": bilan.get("compte", "")})
                if bilan.get("valable_jusqu_au"):
                    fiche["valable_jusqu_au"] = bilan["valable_jusqu_au"]
                dire("[%s] jeton renouvelé, secret %s mis à jour%s." % (
                    slug, client["secret_jeton"],
                    (", valable jusqu'au %s" % fiche["valable_jusqu_au"]) if fiche.get("valable_jusqu_au") else ""))
                if avant not in (None, "ok"):
                    tickets.fermer(titre=titre, commentaire="Jeton renouvelé le %s : fermeture automatique."
                                   % maintenant.strftime("%Y-%m-%d"))
            else:
                echecs += 1
                suite = int(fiche.get("echecs_consecutifs", 0)) + 1
                fiche.update({"resultat": "echec", "message": bilan["message"], "echecs_consecutifs": suite})
                signaler_erreur("[%s] renouvellement du jeton en échec : %s" % (slug, bilan["message"]))
                grave = not bilan.get("jeton_actuel_valide") or bilan.get("secret_non_ecrit") or suite >= 2
                if grave:
                    if not bilan.get("jeton_actuel_valide"):
                        quoi = ("Le jeton actuel ne fonctionne plus : les publications de ce client sont arrêtées.\n"
                                "À faire : créer un nouveau jeton Instagram et remplacer le secret `%s` "
                                "(voir INSTALLATION.md, partie « Pour chaque nouveau client »)." % client["secret_jeton"])
                    else:
                        quoi = ("Le jeton actuel fonctionne encore, les publications continuent.\n"
                                "Sans renouvellement, il expirera 60 jours après son dernier renouvellement%s.\n"
                                "À faire si ce ticket reste ouvert après le prochain passage (le 1er ou le 15) : créer un nouveau "
                                "jeton Instagram et remplacer le secret `%s`."
                                % ((" (vers le %s)" % fiche["valable_jusqu_au"]) if fiche.get("valable_jusqu_au") else "",
                                   client["secret_jeton"]))
                    tickets.signaler(
                        titre,
                        "Le jeton Instagram de **%s** (`%s`) n'a pas pu être renouvelé.\n\n- Erreur : %s\n\n%s\n"
                        "Ce ticket se ferme seul au prochain renouvellement réussi."
                        % (client.get("nom", slug), slug, bilan["message"], quoi),
                        commentaire="Nouvel échec le %s : %s" % (maintenant.strftime("%Y-%m-%d"), bilan["message"]))
                else:
                    avertir("[%s] premier échec, jeton actuel encore valide : pas de ticket. "
                            "Normal si le jeton a moins de 24 h." % slug)
        etat["clients"][slug] = fiche

    # 3. Une ligne datée, toujours (elle garde aussi le dépôt actif au sens de GitHub).
    resume = "%d jeton(s) renouvelé(s), %d échec(s), jeton GitHub : %s" % (renouveles, echecs, github["etat"])
    etat["historique"] = (etat["historique"] + [{"quand": iso(maintenant), "resume": resume}])[-HISTORIQUE_MAX:]
    commun.ecrire_json(chemin, etat)
    dire("Passage terminé : %s." % resume)
    commun.resumer("### Renouvellement des jetons")
    commun.resumer(resume)
    if args.pousser:
        try:
            commun.enregistrer(racine, [os.path.join("etat", "jetons.json")],
                               "Jetons : passage du %s (%s)" % (maintenant.strftime("%Y-%m-%d"), resume),
                               temps, config["branche"])
        except ErreurGit as e:
            signaler_erreur("etat/jetons.json non enregistré dans le dépôt : %s" % e)
            return 1
    return 1 if echecs else 0


def lancer():
    try:
        return principal()
    except Exception as e:  # jamais de trace brute : tout ce qui sort est masqué
        commun.signaler_imprevu("renouvellement des jetons", e)
        return 1


if __name__ == "__main__":
    sys.exit(lancer())
