#!/usr/bin/env python3
"""Faux serveurs pour les tests : Instagram, GitHub (tickets) et Pexels, sur un seul port local.

Rien ne sort de la machine. Aucun vrai jeton n'est nécessaire.

Instagram (racine du serveur) :
  POST /{id}/media                    cibles : image, element, carrousel, story, reel (ou media pour toutes)
  GET  /{conteneur}?fields=status_code   cible : statut
  POST /{id}/media_publish            cible : publier
  POST /{media}/comments              cible : commentaire
  GET  /{id}/media?fields=caption,timestamp   cible : liste
  GET  /me                            cible : moi
  GET  /refresh_access_token          cible : rafraichir
GitHub : /github/repos/{proprietaire}/{depot}[/issues...]
Pexels : /pexels/v1/search

Pannes programmables : serveur.programmer("element", fois=2, erreur=ERREUR_FATALE)
"""

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ERREUR_FATALE = {"message": "Fatal", "type": "OAuthException", "code": -1, "error_subcode": 2207032,
                 "is_transient": False, "fbtrace_id": "FAUX"}
ERREUR_JETON = {"message": "Error validating access token: Session has expired.", "type": "OAuthException",
                "code": 190, "fbtrace_id": "FAUX"}
ERREUR_LIEU = {"message": "Invalid parameter", "type": "OAuthException", "code": 100,
               "error_user_msg": "Param location_id is not a valid location page ID", "fbtrace_id": "FAUX"}
ERREUR_PERMISSION = {"message": "Application does not have permission for this action", "type": "OAuthException",
                     "code": 10, "fbtrace_id": "FAUX"}


class FauxServeur:
    def __init__(self):
        self.verrou = threading.RLock()
        self.comptes = {}        # ig_user_id -> {"username", "medias", "stories"}
        self.jetons = {}         # jeton -> ig_user_id
        self.conteneurs = {}     # identifiant -> {"proprietaire", "champs", "statuts", "publie"}
        self.commentaires = []   # (media_id, message)
        self.requetes = []       # {"methode", "chemin", "cible", "params", "corps", "autorisation"}
        self.pannes = []
        self.statuts_par_defaut = ["FINISHED"]
        self.compteur = 1000
        # GitHub
        self.jetons_github = {}  # jeton -> valeur de l'en-tête d'expiration ("" = aucune)
        self.tickets = []        # {"number", "title", "body", "state", "comments"}
        self.github_en_panne = False
        # Pexels
        self.cle_pexels = ""
        self.reponse_pexels = {"photos": [], "total_results": 0}
        self._httpd = None
        self._fil = None

    # ------------------------------------------------------------ cycle de vie

    def demarrer(self):
        serveur = self

        class Gestionnaire(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def do_GET(self):
                serveur._traiter(self, "GET")

            def do_POST(self):
                serveur._traiter(self, "POST")

            def do_PATCH(self):
                serveur._traiter(self, "PATCH")

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Gestionnaire)
        self._httpd.daemon_threads = True
        self._fil = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._fil.start()
        return self

    def arreter(self):
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    @property
    def adresse(self):
        return "http://127.0.0.1:%d" % self._httpd.server_address[1]

    # ------------------------------------------------------------ préparation

    def ajouter_compte(self, ig_user_id, username, jeton):
        self.comptes[ig_user_id] = {"username": username, "medias": [], "stories": []}
        self.jetons[jeton] = ig_user_id

    def programmer(self, cible, fois=1, http=400, erreur=None, si=None, effet=None):
        """Les `fois` prochaines requêtes de cette cible échouent (si la condition `si` est vraie)."""
        self.pannes.append({"cible": cible, "fois": fois, "http": http,
                            "erreur": dict(erreur if erreur is not None else ERREUR_FATALE), "si": si, "effet": effet})

    def effacer_pannes(self):
        self.pannes = []

    def cibles(self):
        """Suite des cibles Instagram reçues, dans l'ordre."""
        return [r["cible"] for r in self.requetes if r["cible"] and not r["cible"].startswith(("github", "pexels"))]

    def compter(self, cible):
        return sum(1 for r in self.requetes if r["cible"] == cible)

    def tickets_ouverts(self):
        return [t for t in self.tickets if t["state"] == "open"]

    # ------------------------------------------------------------ traitement

    def _nouvel_id(self):
        self.compteur += 1
        return "1789%013d" % self.compteur

    def _repondre(self, gestionnaire, statut, corps, entetes=None):
        donnees = json.dumps(corps, ensure_ascii=False).encode("utf-8")
        gestionnaire.send_response(statut)
        gestionnaire.send_header("Content-Type", "application/json; charset=utf-8")
        gestionnaire.send_header("Content-Length", str(len(donnees)))
        for nom, valeur in (entetes or {}).items():
            gestionnaire.send_header(nom, valeur)
        gestionnaire.end_headers()
        gestionnaire.wfile.write(donnees)

    def _traiter(self, gestionnaire, methode):
        analyse = urllib.parse.urlsplit(gestionnaire.path)
        params = {k: v[0] for k, v in urllib.parse.parse_qs(analyse.query).items()}
        longueur = int(gestionnaire.headers.get("Content-Length") or 0)
        brut = gestionnaire.rfile.read(longueur) if longueur else b""
        corps = {}
        if brut:
            genre = gestionnaire.headers.get("Content-Type", "")
            try:
                if "json" in genre:
                    corps = json.loads(brut.decode("utf-8"))
                else:
                    corps = {k: v[0] for k, v in urllib.parse.parse_qs(brut.decode("utf-8")).items()}
            except ValueError:
                corps = {}
        autorisation = gestionnaire.headers.get("Authorization", "")
        chemin = analyse.path
        with self.verrou:
            if chemin.startswith("/github/"):
                statut, reponse, entetes, cible = self._github(methode, chemin[len("/github"):], params, corps, autorisation)
            elif chemin.startswith("/pexels/"):
                statut, reponse, entetes, cible = self._pexels(chemin[len("/pexels"):], params, autorisation)
            else:
                statut, reponse, entetes, cible = self._instagram(methode, chemin, params, corps, autorisation)
            self.requetes.append({"methode": methode, "chemin": chemin, "cible": cible, "params": params,
                                  "corps": corps, "autorisation": autorisation, "statut": statut})
        self._repondre(gestionnaire, statut, reponse, entetes)

    # ------------------------------------------------------------ Instagram

    def _cible_instagram(self, methode, morceaux, corps):
        if methode == "GET" and morceaux == ["me"]:
            return "moi"
        if methode == "GET" and morceaux == ["refresh_access_token"]:
            return "rafraichir"
        if len(morceaux) == 2 and morceaux[1] == "media":
            if methode == "GET":
                return "liste"
            if corps.get("is_carousel_item") in (True, "true", "1"):
                return "element"
            return {"CAROUSEL": "carrousel", "STORIES": "story", "REELS": "reel"}.get(str(corps.get("media_type", "")), "image")
        if methode == "POST" and len(morceaux) == 2 and morceaux[1] == "media_publish":
            return "publier"
        if methode == "POST" and len(morceaux) == 2 and morceaux[1] == "comments":
            return "commentaire"
        if methode == "GET" and len(morceaux) == 1:
            return "statut"
        return ""

    def _panne(self, cible, donnees):
        for panne in self.pannes:
            if panne["fois"] <= 0:
                continue
            if panne["cible"] != cible and not (panne["cible"] == "media" and cible in ("image", "element", "carrousel", "story", "reel")):
                continue
            if panne["si"] is not None and not panne["si"](donnees):
                continue
            panne["fois"] -= 1
            return panne
        return None

    def _instagram(self, methode, chemin, params, corps, autorisation):
        morceaux = [m for m in chemin.split("/") if m]
        cible = self._cible_instagram(methode, morceaux, corps)
        if not cible:
            return 404, {"error": {"message": "Unsupported request", "type": "GraphMethodException", "code": 100}}, {}, ""
        if cible == "rafraichir":
            jeton = params.get("access_token", "")
        else:
            jeton = autorisation[7:] if autorisation.startswith("Bearer ") else ""
        proprietaire = self.jetons.get(jeton)
        if proprietaire is None:
            return 400, {"error": dict(ERREUR_JETON)}, {}, cible
        panne = self._panne(cible, corps if methode == "POST" else params)
        if panne is not None:
            if panne["effet"] is not None:
                panne["effet"](self, proprietaire, corps)
            return panne["http"], {"error": panne["erreur"]}, {}, cible
        compte = self.comptes[proprietaire]

        if cible == "moi":
            return 200, {"user_id": proprietaire, "username": compte["username"], "id": "99" + proprietaire[2:]}, {}, cible
        if cible == "rafraichir":
            if params.get("grant_type") != "ig_refresh_token":
                return 400, {"error": {"message": "Invalid grant_type", "type": "OAuthException", "code": 100}}, {}, cible
            nouveau = jeton + "-renouvele%d" % (len(self.jetons) + 1)
            self.jetons[nouveau] = proprietaire
            return 200, {"access_token": nouveau, "token_type": "bearer", "expires_in": 5184000}, {}, cible
        if cible == "statut":
            conteneur = self.conteneurs.get(morceaux[0])
            if conteneur is None or conteneur["proprietaire"] != proprietaire:
                return 400, {"error": {"message": "Object does not exist", "type": "GraphMethodException", "code": 100, "error_subcode": 33}}, {}, cible
            statut = conteneur["statuts"][0]
            if len(conteneur["statuts"]) > 1:
                conteneur["statuts"].pop(0)
            return 200, {"status_code": statut, "id": morceaux[0]}, {}, cible
        if morceaux[0] != proprietaire and cible != "commentaire":
            return 400, {"error": dict(ERREUR_PERMISSION)}, {}, cible
        if cible == "liste":
            limite = int(params.get("limit", "25"))
            donnees = [{"caption": m["caption"], "timestamp": m["timestamp"], "id": m["id"]} for m in compte["medias"][:limite]]
            return 200, {"data": donnees, "paging": {}}, {}, cible
        if cible in ("image", "element", "carrousel", "story", "reel"):
            if cible == "carrousel":
                enfants = [e for e in str(corps.get("children", "")).split(",") if e]
                if not 2 <= len(enfants) <= 20 or any(e not in self.conteneurs for e in enfants):
                    return 400, {"error": {"message": "Invalid parameter", "type": "OAuthException", "code": 100,
                                           "error_user_msg": "children invalides"}}, {}, cible
            elif cible == "reel":
                if not corps.get("video_url"):
                    return 400, {"error": {"message": "video_url manquant", "type": "OAuthException", "code": 100}}, {}, cible
            elif not corps.get("image_url"):
                return 400, {"error": {"message": "image_url manquant", "type": "OAuthException", "code": 100}}, {}, cible
            identifiant = self._nouvel_id()
            self.conteneurs[identifiant] = {"proprietaire": proprietaire, "champs": dict(corps), "genre": cible,
                                            "statuts": list(self.statuts_par_defaut), "publie": False}
            return 200, {"id": identifiant}, {}, cible
        if cible == "publier":
            return self._publier(proprietaire, str(corps.get("creation_id", ""))) + ({}, cible)
        if cible == "commentaire":
            if not any(m["id"] == morceaux[0] for m in compte["medias"]):
                return 400, {"error": {"message": "Object does not exist", "type": "GraphMethodException", "code": 100}}, {}, cible
            self.commentaires.append((morceaux[0], str(corps.get("message", ""))))
            return 200, {"id": self._nouvel_id()}, {}, cible
        return 404, {"error": {"message": "Unsupported request", "code": 100}}, {}, cible

    def _publier(self, proprietaire, identifiant):
        conteneur = self.conteneurs.get(identifiant)
        if conteneur is None or conteneur["proprietaire"] != proprietaire:
            return 400, {"error": {"message": "Media ID is not available", "type": "OAuthException", "code": 9007, "error_subcode": 2207027}}
        if conteneur["publie"] or conteneur["statuts"][0] != "FINISHED":
            return 400, {"error": {"message": "Media ID is not available", "type": "OAuthException", "code": 9007, "error_subcode": 2207027}}
        conteneur["publie"] = True
        media = {"id": self._nouvel_id(), "caption": conteneur["champs"].get("caption", ""),
                 "timestamp": "2027-01-01T00:00:00+0000", "conteneur": identifiant, "genre": conteneur["genre"],
                 "champs": conteneur["champs"]}
        compte = self.comptes[proprietaire]
        if conteneur["genre"] == "story":
            compte["stories"].insert(0, media)
        else:
            compte["medias"].insert(0, media)
        return 200, {"id": media["id"]}

    def publier_malgre_tout(self, proprietaire, corps):
        """Effet de panne : la publication a lieu, mais la réponse est une erreur (réponse perdue)."""
        self._publier(proprietaire, str(corps.get("creation_id", "")))

    # ------------------------------------------------------------ GitHub

    def _github(self, methode, chemin, params, corps, autorisation):
        jeton = autorisation[7:] if autorisation.startswith("Bearer ") else ""
        if jeton not in self.jetons_github:
            return 401, {"message": "Bad credentials"}, {}, "github"
        if self.github_en_panne:
            return 500, {"message": "Server Error"}, {}, "github"
        morceaux = [m for m in chemin.split("/") if m]
        if len(morceaux) < 3 or morceaux[0] != "repos":
            return 404, {"message": "Not Found"}, {}, "github"
        suite = morceaux[3:]
        entetes = {}
        if self.jetons_github[jeton]:
            entetes["github-authentication-token-expiration"] = self.jetons_github[jeton]
        if not suite and methode == "GET":
            return 200, {"full_name": "/".join(morceaux[1:3])}, entetes, "github_depot"
        if suite == ["issues"] and methode == "GET":
            ouverts = [dict(t) for t in self.tickets if t["state"] == params.get("state", "open")]
            page, par_page = int(params.get("page", "1")), int(params.get("per_page", "30"))
            return 200, ouverts[(page - 1) * par_page: page * par_page], entetes, "github_liste"
        if suite == ["issues"] and methode == "POST":
            ticket = {"number": len(self.tickets) + 1, "title": corps.get("title", ""), "body": corps.get("body", ""),
                      "state": "open", "comments": []}
            self.tickets.append(ticket)
            return 201, dict(ticket), entetes, "github_creation"
        if len(suite) >= 2 and suite[0] == "issues" and suite[1].isdigit():
            ticket = next((t for t in self.tickets if t["number"] == int(suite[1])), None)
            if ticket is None:
                return 404, {"message": "Not Found"}, {}, "github"
            if len(suite) == 3 and suite[2] == "comments" and methode == "POST":
                ticket["comments"].append(corps.get("body", ""))
                return 201, {"id": len(ticket["comments"])}, entetes, "github_commentaire"
            if len(suite) == 2 and methode == "PATCH":
                ticket["state"] = corps.get("state", ticket["state"])
                return 200, dict(ticket), entetes, "github_fermeture"
        return 404, {"message": "Not Found"}, {}, "github"

    # ------------------------------------------------------------ Pexels

    def _pexels(self, chemin, params, autorisation):
        if chemin != "/v1/search":
            return 404, {"error": "Not Found"}, {}, "pexels"
        if not self.cle_pexels or autorisation != self.cle_pexels:
            return 401, {"error": "Unauthorized"}, {}, "pexels"
        return 200, self.reponse_pexels, {}, "pexels"


if __name__ == "__main__":
    import time
    faux = FauxServeur().demarrer()
    faux.ajouter_compte("17840000000000001", "compte_essai", "JETON-DE-TEST-LOCAL")
    print("Faux serveur en écoute sur %s (Ctrl+C pour arrêter)" % faux.adresse)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        faux.arreter()
