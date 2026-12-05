#!/usr/bin/env python3
"""Tests de la publication automatique. Aucun vrai jeton, aucun appel à Instagram ni à GitHub.

    python3 -m unittest discover -s tests -v

Tout passe par tests/faux_instagram.py (serveur local) et par une horloge fictive :
les attentes ne dorment pas, elles avancent l'heure.
"""

import contextlib
import glob
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

ICI = os.path.dirname(os.path.abspath(__file__))
DEPOT = os.path.dirname(ICI)
sys.path.insert(0, os.path.join(DEPOT, "scripts"))
sys.path.insert(0, ICI)

import commun  # noqa: E402
import publier  # noqa: E402
import recherche_pexels  # noqa: E402
import renouveler_jetons  # noqa: E402
import verifier  # noqa: E402
from faux_instagram import ERREUR_FATALE, ERREUR_LIEU, ERREUR_PERMISSION, FauxServeur  # noqa: E402

# Valeurs factices, fabriquées pour les tests. Elles ne donnent accès à rien.
# Les préfixes sont collés à l'exécution : aucune chaîne en forme de jeton n'est écrite dans ce fichier,
# ce qui évite une fausse alerte des détecteurs de secrets à la publication du dépôt.
P_IG, P_FLUX, P_PAT = "IG" + "AA", "gh" + "s_", "github" + "_pat_"
JETON = P_IG + "fauxJetonDeTest0123456789abcdefghijklmnopqrstuv"
JETON_PERIME = P_IG + "jetonPerime0123456789abcdefghijklmnopqrs"
JETON_WORKFLOW = P_FLUX + "fauxJetonDuWorkflow0123456789abcd"
JETON_PAT = P_PAT + "fauxJetonPortee0123456789abcdefgh"
CLE_PEXELS = "fausseClePexels0123456789abcdefghijklmnop"
IG_ID = "17840000000000001"
SLUG = "essai"
IMAGES = "https://raw.githubusercontent.com/proprio/depot/main/clients/essai/images/2027-01/"
LEGENDE_1 = "Premier post de test : un carrousel de trois images.\n\nIl sert à vérifier la publication."
TITRE_ECHEC = "[essai] Publication en échec (post du 2027-01-05)"


def calendrier_de_test():
    return [
        {"id": "p001", "date": "2027-01-05", "heure": "17:30", "type": "carrousel",
         "image_url": IMAGES + "05.jpg", "images": [IMAGES + "05.jpg", IMAGES + "05-02.jpg", IMAGES + "05-03.jpg"],
         "legende": LEGENDE_1, "premier_commentaire": "#test #carrousel",
         "alt_text": "A" * 1200, "titre": "Carrousel de test"},
        {"id": "p002", "date": "2027-01-08", "type": "image", "image_url": IMAGES + "08.jpg",
         "legende": "Deuxième post de test : une image seule.", "premier_commentaire": "",
         "alt_text": "Une image de test.", "titre": "Image de test"},
        {"id": "p003", "date": "2027-01-12", "heure": "12:15", "type": "image", "image_url": IMAGES + "12.jpg",
         "legende": "Troisième post de test : une image avec story.", "premier_commentaire": "#test #story",
         "alt_text": "Une image de test avec story.", "story_url": IMAGES + "12-story.jpg", "titre": "Story de test"},
        # Post lointain : sans lui, la veille « calendrier bientôt vide » se déclencherait dans chaque test.
        {"id": "p004", "date": "2027-06-01", "type": "image", "image_url": IMAGES + "30.jpg",
         "legende": "Quatrième post de test, loin dans le calendrier.", "titre": "Post lointain"},
    ]


class TempsFictif(commun.Temps):
    """Horloge de test : attendre() avance l'heure sans dormir."""

    def __init__(self, instant, a_l_attente=None):
        self.instant = commun.lire_instant(instant) if isinstance(instant, str) else instant
        self.attentes = []
        self.a_l_attente = a_l_attente

    def maintenant(self):
        return self.instant

    def attendre(self, secondes):
        if secondes > 0:
            self.attentes.append(round(secondes))
            self.instant += timedelta(seconds=secondes)
            if self.a_l_attente:
                self.a_l_attente(self)


def ecrire(chemin, donnees):
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    with open(chemin, "w", encoding="utf-8") as f:
        if isinstance(donnees, str):
            f.write(donnees)
        else:
            json.dump(donnees, f, ensure_ascii=False, indent=2)


def lire(chemin):
    with open(chemin, "r", encoding="utf-8") as f:
        return json.load(f)


class Base(unittest.TestCase):
    """Dépôt temporaire avec un client « essai » actif, faux serveur et environnement isolé."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="insta-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.racine = os.path.join(self.tmp, "depot")
        self.faux = FauxServeur().demarrer()
        self.addCleanup(self.faux.arreter)
        self.faux.ajouter_compte(IG_ID, "compte_essai", JETON)
        self.faux.jetons_github[JETON_WORKFLOW] = ""
        self.sorties = []
        commun._SECRETS_CONNUS.clear()
        environnement = {
            "API_BASE": self.faux.adresse,
            "GITHUB_API_URL": self.faux.adresse + "/github",
            "GITHUB_REPOSITORY": "proprio/depot",
            "GITHUB_TOKEN": JETON_WORKFLOW,
            "SECRETS_JSON": json.dumps({"IG_TOKEN_ESSAI": JETON, "github_token": JETON_WORKFLOW}),
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            "GIT_AUTHOR_NAME": "robot de test", "GIT_AUTHOR_EMAIL": "robot@example.invalid",
            "GIT_COMMITTER_NAME": "robot de test", "GIT_COMMITTER_EMAIL": "robot@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
        }
        correctif = mock.patch.dict(os.environ, environnement)
        correctif.start()
        self.addCleanup(correctif.stop)
        for nom in ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "GH_TOKEN", "PEXELS_API_KEY", "PEXELS_API_BASE",
                    "EVENEMENT", "ENTREE_CLIENT", "ENTREE_DATE", "ENTREE_MODE"):
            os.environ.pop(nom, None)
        self.creer_depot()

    def tearDown(self):
        self.verifier_aucun_secret()

    # ------------------------------------------------------------ outils

    def creer_depot(self):
        ecrire(os.path.join(self.racine, "config.json"),
               {"mention": "tomhodet", "depot": "proprio/depot", "branche": "main",
                "api_base": "http://adresse-jamais-appelee.invalid"})
        self.regler_client()
        ecrire(self.chemin("calendrier.json"), calendrier_de_test())

    def chemin(self, *morceaux):
        return os.path.join(self.racine, "clients", SLUG, *morceaux)

    def regler_client(self, **reglages):
        client = {"slug": SLUG, "nom": "Client d'essai", "actif": True, "ig_user_id": IG_ID,
                  "secret_jeton": "IG_TOKEN_ESSAI", "fuseau": "Europe/Paris", "heure_defaut": "17:30",
                  "plage_publication": ["07:00", "21:30"], "rattrapage_heures": 20, "location_id": "",
                  "story_auto": False, "alt_text": True}
        client.update(reglages)
        ecrire(self.chemin("client.json"), client)

    def passer(self, *options, maintenant="2027-01-05T17:30:00+01:00", temps=None, racine=None):
        temps = temps or TempsFictif(maintenant)
        tampon = io.StringIO()
        with contextlib.redirect_stdout(tampon):
            code = publier.principal(["--racine", racine or self.racine] + list(options), temps=temps)
        self.sorties.append(tampon.getvalue())
        return code, tampon.getvalue(), temps

    def publies(self):
        return commun.lire_json(self.chemin("etat", "publies.json"), [])

    def journal(self):
        return commun.lire_json(self.chemin("etat", "journal.json"), [])

    def evenements(self):
        return [e["evenement"] for e in self.journal()]

    def suivi(self):
        return commun.lire_json(self.chemin("etat", "suivi.json"), {})

    def medias(self):
        return self.faux.comptes[IG_ID]["medias"]

    def verifier_aucun_secret(self):
        """Aucun jeton ni adresse à jeton dans les sorties, les fichiers du dépôt ou les tickets."""
        textes = list(self.sorties)
        for dossier, sous_dossiers, fichiers in os.walk(self.tmp):
            if ".git" in sous_dossiers:
                sous_dossiers.remove(".git")
            if os.path.basename(dossier) in ("origine.git", "bin"):
                sous_dossiers[:] = []
                continue
            for nom in fichiers:
                if nom.endswith((".json", ".md", ".txt")) and nom != "faux_gh.json":
                    with open(os.path.join(dossier, nom), "r", encoding="utf-8", errors="replace") as f:
                        textes.append(f.read())
        for ticket in self.faux.tickets:
            textes += [ticket["title"], ticket["body"]] + ticket["comments"]
        for texte in textes:
            self.assertNotIn("access_token=", texte.replace("access_token=***", ""))
            self.assertNotIn("Bearer ", texte)
            for secret in list(self.faux.jetons) + [JETON, JETON_WORKFLOW, JETON_PAT, CLE_PEXELS]:
                self.assertNotIn(secret, texte)


# ====================================================================== publication

class TestPublication(Base):

    def test_simulation_sans_appel_ni_ecriture(self):
        avant = sorted(glob.glob(os.path.join(self.racine, "**"), recursive=True))
        code, sortie, _ = self.passer("--simulation")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.requetes, [])
        self.assertEqual(avant, sorted(glob.glob(os.path.join(self.racine, "**"), recursive=True)))
        self.assertIn("SIMULATION", sortie)
        self.assertIn("serait publié maintenant : post du 2027-01-05", sortie)
        self.assertIn("3 conteneurs d'image", sortie)

    def test_carrousel_reussi(self):
        code, sortie, temps = self.passer()
        self.assertEqual(code, 0, sortie)
        self.assertEqual(self.faux.cibles(), ["liste", "element", "element", "element", "statut", "statut", "statut",
                                              "carrousel", "statut", "publier", "commentaire"])
        self.assertEqual(len(self.medias()), 1)
        media = self.medias()[0]
        self.assertEqual(media["caption"], LEGENDE_1)
        self.assertEqual(len(media["champs"]["children"].split(",")), 3)
        self.assertNotIn("location_id", media["champs"])
        elements = [r for r in self.faux.requetes if r["cible"] == "element"]
        self.assertEqual([e["corps"]["image_url"] for e in elements],
                         [IMAGES + "05.jpg", IMAGES + "05-02.jpg", IMAGES + "05-03.jpg"])
        for element in elements:
            self.assertIs(element["corps"]["is_carousel_item"], True)
            self.assertEqual(len(element["corps"]["alt_text"]), 1000)   # coupé à 1000 caractères
            self.assertNotIn("caption", element["corps"])
        self.assertTrue(all(r["autorisation"] == "Bearer " + JETON for r in self.faux.requetes))
        self.assertTrue(all("access_token" not in r["params"] for r in self.faux.requetes))
        liste = self.faux.requetes[0]
        self.assertEqual(liste["params"], {"fields": "caption,timestamp", "limit": "10"})
        self.assertEqual(self.faux.commentaires, [(media["id"], "#test #carrousel")])
        self.assertIn(10, temps.attentes)   # pause avant le premier commentaire
        paru = self.publies()
        self.assertEqual(len(paru), 1)
        self.assertEqual(paru[0]["date"], "2027-01-05")
        self.assertEqual(paru[0]["media_id"], media["id"])
        self.assertEqual(paru[0]["nb_images"], 3)
        self.assertEqual(paru[0]["commentaire"], "ok")
        self.assertEqual(paru[0]["origine"], "publication")
        self.assertEqual(paru[0]["publie_le"], "2027-01-05T16:30:08Z")
        self.assertIn("publication", self.evenements())
        self.assertEqual(self.faux.tickets, [])

    def test_image_seule_avec_heure_par_defaut(self):
        code, _, _ = self.passer(maintenant="2027-01-08T17:31:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), ["liste", "image", "statut", "publier"])   # pas de commentaire vide
        champs = self.medias()[0]["champs"]
        self.assertEqual(champs["image_url"], IMAGES + "08.jpg")
        self.assertEqual(champs["alt_text"], "Une image de test.")
        self.assertNotIn("media_type", champs)
        self.assertEqual(self.publies()[0]["commentaire"], "aucun")

    def test_texte_alternatif_desactive(self):
        self.regler_client(alt_text=False)
        self.passer()
        for requete in self.faux.requetes:
            self.assertNotIn("alt_text", requete["corps"])

    def test_deux_erreurs_2207032_puis_succes(self):
        self.faux.programmer("element", fois=2, erreur=ERREUR_FATALE)
        code, sortie, temps = self.passer()
        self.assertEqual(code, 0, sortie)
        self.assertEqual(temps.attentes[:2], [10, 30])
        self.assertEqual(self.faux.compter("element"), 5)
        self.assertEqual(len(self.medias()), 1)
        self.assertEqual(len(self.publies()), 1)
        self.assertIn("après 2 relance(s)", self.journal()[-1]["message"])
        self.assertIn("sous-code 2207032", sortie)
        self.assertEqual(self.faux.tickets, [])

    def test_erreur_500_et_is_transient_sont_relances(self):
        self.faux.programmer("carrousel", fois=1, http=500, erreur={"message": "Erreur interne", "code": 2})
        self.faux.programmer("publier", fois=1, http=400, erreur={"message": "Réessayez", "code": 9, "is_transient": True})
        code, _, temps = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.medias()), 1)
        self.assertEqual([a for a in temps.attentes if a in (10, 30)][:2], [10, 10])

    def test_echec_definitif_puis_succes_et_fermeture_du_ticket(self):
        self.faux.programmer("element", fois=999, erreur=ERREUR_FATALE)
        code, sortie, temps = self.passer()
        self.assertEqual(code, 0)   # l'alerte est partie par ticket : le passage lui-même n'est pas en erreur
        self.assertIn("1 échec(s), signalé(s) par ticket", sortie)
        self.assertEqual(temps.attentes, [10, 30, 60, 120, 240])
        self.assertEqual(self.faux.compter("element"), 6)
        self.assertEqual(self.medias(), [])
        self.assertEqual(self.publies(), [])
        self.assertEqual(self.evenements(), ["publication_echec"])
        self.assertIn("2207032", self.journal()[0]["message"])
        ouverts = self.faux.tickets_ouverts()
        self.assertEqual([t["title"] for t in ouverts], [TITRE_ECHEC])
        self.assertTrue(ouverts[0]["body"].startswith("@tomhodet\n"))
        self.assertIn("2207032", ouverts[0]["body"])
        self.assertIn("2027-01-06 à 13:30", ouverts[0]["body"])   # fin de la fenêtre de rattrapage
        incident = self.suivi()["incident"]
        self.assertEqual((incident["date_post"], incident["tentatives"], incident["ticket"]), ("2027-01-05", 1, 1))

        # Passage suivant, toujours en panne : un commentaire, pas de second ticket.
        code, _, _ = self.passer(maintenant="2027-01-05T18:00:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.faux.tickets), 1)
        self.assertEqual(len(self.faux.tickets[0]["comments"]), 1)
        self.assertIn("essai 2", self.faux.tickets[0]["comments"][0])
        self.assertEqual(self.suivi()["incident"]["tentatives"], 2)

        # Instagram remarche : le post part, le ticket se ferme seul.
        self.faux.effacer_pannes()
        code, _, _ = self.passer(maintenant="2027-01-05T18:30:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.medias()), 1)
        self.assertEqual(len(self.publies()), 1)
        self.assertEqual(self.faux.tickets_ouverts(), [])
        self.assertIn("Résolu", self.faux.tickets[0]["comments"][-1])
        self.assertNotIn("incident", self.suivi())
        self.assertIn("incident_clos", self.evenements())

    def test_anti_doublon_par_l_etat(self):
        ecrire(self.chemin("etat", "publies.json"), [{"date": "2027-01-05", "media_id": "1", "publie_le": "2027-01-05T16:30:00Z"}])
        code, sortie, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), [])
        self.assertIn("rien à publier", sortie)

    def test_anti_doublon_par_l_etat_si_le_post_a_change_de_date(self):
        ecrire(self.chemin("etat", "publies.json"),
               [{"date": "2027-01-04", "debut_legende": commun.debut_legende(LEGENDE_1), "publie_le": "2027-01-04T16:30:00Z"}])
        self.passer()
        self.assertEqual(self.faux.cibles(), [])

    def test_anti_doublon_par_la_legende(self):
        self.medias().append({"id": "17890000000000042", "timestamp": "2027-01-05T16:00:00+0000",
                              "caption": "Premier post de test :  un carrousel de trois images.\nIl sert à vérifier la publication."})
        code, _, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), ["liste"])
        self.assertEqual(len(self.medias()), 1)
        paru = self.publies()
        self.assertEqual((paru[0]["origine"], paru[0]["media_id"]), ("retrouve", "17890000000000042"))
        self.assertIn("deja_paru", self.evenements())
        # Au passage suivant, l'état suffit : plus aucun appel.
        self.passer(maintenant="2027-01-05T18:00:00+01:00")
        self.assertEqual(self.faux.cibles(), ["liste"])

    def test_reponse_de_publication_perdue_sans_double_post(self):
        self.faux.programmer("publier", fois=1, http=500, erreur={"message": "Délai dépassé", "code": 2},
                             effet=FauxServeur.publier_malgre_tout)
        code, _, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.medias()), 1)
        self.assertEqual(self.faux.compter("publier"), 1)
        self.assertEqual(self.publies()[0]["media_id"], self.medias()[0]["id"])

    def test_publication_relancee_meme_si_la_relecture_echoue(self):
        self.faux.programmer("publier", fois=1, http=500, erreur={"message": "Erreur interne", "code": 2})
        self.faux.programmer("liste", fois=1, http=500, erreur={"message": "Erreur interne", "code": 2},
                             si=lambda params: len(self.faux.conteneurs) > 0)
        code, _, temps = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.compter("publier"), 2)
        self.assertEqual(len(self.medias()), 1)

    def test_lieu_accepte_sur_le_carrousel_seulement(self):
        self.regler_client(location_id="106078429431815")
        code, _, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.medias()[0]["champs"]["location_id"], "106078429431815")
        for element in (r for r in self.faux.requetes if r["cible"] == "element"):
            self.assertNotIn("location_id", element["corps"])
        self.assertEqual(self.publies()[0]["lieu"], "ok")

    def test_lieu_refuse_puis_publication_sans_lieu(self):
        self.regler_client(location_id="106078429431815")
        self.faux.programmer("carrousel", fois=999, erreur=ERREUR_LIEU, si=lambda corps: "location_id" in corps)
        code, sortie, _ = self.passer()
        self.assertEqual(code, 0, sortie)
        self.assertEqual(len(self.medias()), 1)
        self.assertNotIn("location_id", self.medias()[0]["champs"])
        self.assertEqual(self.faux.compter("carrousel"), 2)
        self.assertEqual(self.faux.compter("element"), 3)   # les images ne sont pas recréées
        self.assertEqual(self.publies()[0]["lieu"], "refuse")
        self.assertIn("lieu_refuse", self.evenements())
        self.assertEqual(self.faux.tickets, [])

    def test_lieu_du_post_prioritaire_et_refuse_sur_image_seule(self):
        calendrier = calendrier_de_test()
        calendrier[1]["location_id"] = "222"
        ecrire(self.chemin("calendrier.json"), calendrier)
        self.regler_client(location_id="111")
        self.faux.programmer("image", fois=999, erreur=ERREUR_LIEU, si=lambda corps: "location_id" in corps)
        code, _, _ = self.passer(maintenant="2027-01-08T17:30:00+01:00")
        self.assertEqual(code, 0)
        images = [r["corps"].get("location_id") for r in self.faux.requetes if r["cible"] == "image"]
        self.assertEqual(images, ["222", None])
        self.assertEqual(len(self.medias()), 1)

    def test_client_inactif(self):
        self.regler_client(actif=False)
        code, sortie, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.requetes, [])
        self.assertIn("suspendue", sortie)
        self.assertEqual(self.publies(), [])

    def test_publication_forcee_refusee_pour_un_client_inactif(self):
        self.regler_client(actif=False)
        code, sortie, _ = self.passer("--client", SLUG, "--date", "2027-01-05", "--publier-vraiment")
        self.assertEqual(self.faux.cibles(), [])
        self.assertEqual(self.medias(), [])
        self.assertIn("rien n'est publié", sortie)

    def test_dossier_modele_ne_publie_jamais(self):
        modele = os.path.join(self.racine, "clients", "_modele")
        shutil.copytree(os.path.join(self.racine, "clients", SLUG), modele)
        client = lire(os.path.join(modele, "client.json"))
        client.update({"slug": "_modele", "actif": True})
        ecrire(os.path.join(modele, "client.json"), client)
        shutil.rmtree(os.path.join(self.racine, "clients", SLUG))
        code, _, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.requetes, [])
        code, _, _ = self.passer("--client", "_modele", "--date", "2027-01-05", "--publier-vraiment")
        self.assertEqual(self.medias(), [])

    def test_secret_absent(self):
        os.environ["SECRETS_JSON"] = json.dumps({"github_token": JETON_WORKFLOW})
        code, sortie, _ = self.passer()
        self.assertEqual(code, 0)   # jamais bloquant
        self.assertEqual(self.faux.cibles(), [])
        self.assertEqual(self.evenements(), ["secret_absent"])
        self.assertEqual(len(self.faux.tickets), 1)
        self.assertIn("IG_TOKEN_ESSAI", self.faux.tickets[0]["body"])
        self.assertIn("AVERTISSEMENT", sortie)
        # Passages suivants : ni nouvelle ligne de journal, ni nouveau ticket, ni commentaire.
        self.passer(maintenant="2027-01-05T18:00:00+01:00")
        self.assertEqual(self.evenements(), ["secret_absent"])
        self.assertEqual(len(self.faux.tickets), 1)
        self.assertEqual(self.faux.tickets[0]["comments"], [])

    def test_secret_absent_ne_bloque_pas_les_autres_clients(self):
        autre = os.path.join(self.racine, "clients", "autre")
        shutil.copytree(os.path.join(self.racine, "clients", SLUG), autre)
        client = lire(os.path.join(autre, "client.json"))
        client.update({"slug": "autre", "secret_jeton": "IG_TOKEN_AUTRE", "ig_user_id": "17840000000000002"})
        ecrire(os.path.join(autre, "client.json"), client)
        code, _, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.medias()), 1)   # « essai » est paru malgré « autre » sans secret

    def test_jeton_invalide_code_190_sans_relance(self):
        os.environ["SECRETS_JSON"] = json.dumps({"IG_TOKEN_ESSAI": JETON_PERIME})
        code, sortie, temps = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), ["liste"])   # un seul appel, aucune relance
        self.assertEqual(temps.attentes, [])
        self.assertEqual(self.medias(), [])
        ticket = self.faux.tickets[0]
        self.assertEqual(ticket["title"], TITRE_ECHEC)
        self.assertIn("code 190", ticket["body"])
        self.assertIn("IG_TOKEN_ESSAI", ticket["body"])
        self.assertNotIn("jetonPerime", ticket["body"] + sortie + json.dumps(self.journal()))
        self.assertEqual(self.suivi()["incident"]["cause"], "jeton")

    def test_fenetre_de_rattrapage(self):
        for maintenant, attendu in (("2027-01-05T16:00:00+01:00", 0),    # trop tôt
                                    ("2027-01-06T13:45:00+01:00", 0)):   # 20 h 15 après : trop tard
            code, _, _ = self.passer(maintenant=maintenant)
            self.assertEqual((code, len(self.medias())), (0, attendu), maintenant)
        self.assertEqual(self.faux.cibles(), [])
        code, _, _ = self.passer(maintenant="2027-01-06T13:00:00+01:00")   # 19 h 30 après : rattrapé
        self.assertEqual(len(self.medias()), 1)
        self.assertEqual(self.publies()[0]["date"], "2027-01-05")

    def test_plage_horaire(self):
        for maintenant in ("2027-01-05T23:00:00+01:00", "2027-01-06T06:47:00+01:00"):   # dû, mais hors plage
            self.passer(maintenant=maintenant)
            self.assertEqual(self.faux.cibles(), [], maintenant)
        self.passer(maintenant="2027-01-06T07:17:00+01:00")   # la plage rouvre à 07:00
        self.assertEqual(len(self.medias()), 1)

    def test_heure_d_ete_et_fuseau(self):
        calendrier = calendrier_de_test()
        calendrier[0]["date"] = "2027-07-06"
        ecrire(self.chemin("calendrier.json"), calendrier)
        self.passer(maintenant="2027-07-06T15:29:00Z")   # 17:29 à Paris en été : une minute d'attente
        self.assertEqual(self.publies()[0]["publie_le"][:16], "2027-07-06T15:30")

    def test_attente_de_l_heure_exacte(self):
        code, sortie, temps = self.passer(maintenant="2027-01-05T17:17:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(temps.attentes[0], 13 * 60)
        self.assertIn("attente de l'heure exacte", sortie)
        self.assertEqual(self.publies()[0]["publie_le"], "2027-01-05T16:30:08Z")
        self.assertEqual(len(self.medias()), 1)

    def test_option_maintenant_en_ligne_de_commande(self):
        """--maintenant fixe l'heure du passage ; time.sleep est remplacé pour ne pas dormir."""
        def lancer(maintenant):
            tampon = io.StringIO()
            with mock.patch.object(commun.time, "sleep") as dodo, contextlib.redirect_stdout(tampon):
                code = publier.principal(["--racine", self.racine, "--maintenant", maintenant])
            self.sorties.append(tampon.getvalue())
            return code, [round(appel.args[0]) for appel in dodo.call_args_list]

        code, pauses = lancer("2027-01-05T15:59:00Z")          # 16:59 à Paris : trop tôt
        self.assertEqual((code, pauses, self.medias()), (0, [], []))
        code, pauses = lancer("2027-01-06T12:45:00Z")          # 13:45 le lendemain : fenêtre dépassée
        self.assertEqual((code, pauses, self.medias()), (0, [], []))
        code, pauses = lancer("2027-01-05T22:00:00Z")          # 23:00 à Paris : hors plage
        self.assertEqual((code, pauses, self.medias()), (0, [], []))
        code, pauses = lancer("2027-01-05T17:29:30+01:00")     # 30 secondes avant : attente puis publication
        self.assertEqual(code, 0)
        self.assertIn(pauses[0], (29, 30))
        self.assertEqual(len(self.medias()), 1)
        self.assertEqual(self.publies()[0]["publie_le"][:16], "2027-01-05T16:29")

    def test_pas_d_attente_au_dela_de_29_minutes(self):
        code, _, temps = self.passer(maintenant="2027-01-05T17:00:00+01:00")   # 30 minutes avant
        self.assertEqual((code, temps.attentes, self.faux.requetes), (0, [], []))
        code, _, temps = self.passer(maintenant="2027-01-05T17:01:30+01:00")   # 28 min 30 avant
        self.assertEqual(temps.attentes[0], 1710)

    def test_post_annule_pendant_l_attente(self):
        def retirer(temps):
            if len(temps.attentes) == 1:
                ecrire(self.chemin("calendrier.json"), calendrier_de_test()[1:])
        code, sortie, _ = self.passer(temps=TempsFictif("2027-01-05T17:17:00+01:00", a_l_attente=retirer))
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.requetes, [])
        self.assertIn("n'est plus à publier", sortie)

    def test_client_suspendu_pendant_l_attente(self):
        def suspendre(temps):
            if len(temps.attentes) == 1:
                self.regler_client(actif=False)
        self.passer(temps=TempsFictif("2027-01-05T17:17:00+01:00", a_l_attente=suspendre))
        self.assertEqual(self.faux.requetes, [])

    def test_story_publiee(self):
        self.regler_client(story_auto=True)
        code, _, _ = self.passer(maintenant="2027-01-12T12:15:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), ["liste", "image", "statut", "publier", "commentaire", "story", "statut", "publier"])
        story = self.faux.comptes[IG_ID]["stories"][0]["champs"]
        self.assertEqual(story, {"media_type": "STORIES", "image_url": IMAGES + "12-story.jpg"})
        self.assertEqual(len(self.medias()), 1)
        self.assertEqual(self.publies()[0]["story"], "ok")

    def test_story_ignoree_si_story_auto_est_faux(self):
        self.passer(maintenant="2027-01-12T12:15:00+01:00")
        self.assertEqual(self.faux.compter("story"), 0)
        self.assertEqual(self.publies()[0]["story"], "aucune")

    def test_story_et_commentaire_en_echec_sans_bloquer(self):
        self.regler_client(story_auto=True)
        self.faux.programmer("commentaire", fois=999, erreur=ERREUR_PERMISSION)
        self.faux.programmer("story", fois=999, erreur=ERREUR_FATALE)
        code, sortie, _ = self.passer(maintenant="2027-01-12T12:15:00+01:00")
        self.assertEqual(code, 0, sortie)
        self.assertEqual(len(self.medias()), 1)
        paru = self.publies()[0]
        self.assertEqual((paru["date"], paru["commentaire"], paru["story"]), ("2027-01-12", "echec", "echec"))
        self.assertEqual(self.faux.comptes[IG_ID]["stories"], [])
        for evenement in ("publication", "commentaire_echec", "story_echec"):
            self.assertIn(evenement, self.evenements())
        self.assertEqual(self.faux.tickets, [])
        # Le post reste « paru » : rien n'est retenté au passage suivant.
        avant = len(self.faux.requetes)
        self.passer(maintenant="2027-01-12T12:47:00+01:00")
        self.assertEqual(len(self.faux.requetes), avant)

    def test_conteneur_en_cours_puis_pret(self):
        self.faux.statuts_par_defaut = ["IN_PROGRESS", "IN_PROGRESS", "FINISHED"]
        code, _, temps = self.passer(maintenant="2027-01-08T17:30:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.compter("statut"), 3)
        self.assertEqual(temps.attentes[:3], [2, 5, 5])

    def test_conteneur_en_erreur(self):
        self.faux.statuts_par_defaut = ["ERROR"]
        code, _, _ = self.passer(maintenant="2027-01-08T17:30:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.faux.tickets_ouverts()), 1)
        self.assertEqual(self.medias(), [])
        self.assertEqual(self.faux.compter("publier"), 0)
        self.assertIn("statut ERROR", self.journal()[-1]["message"])

    def test_reel_experimental(self):
        calendrier = calendrier_de_test()
        calendrier[1].update({"type": "reel", "video_url": IMAGES + "08.mp4", "couverture_url": IMAGES + "08.jpg"})
        ecrire(self.chemin("calendrier.json"), calendrier)
        code, _, _ = self.passer(maintenant="2027-01-08T17:30:00+01:00")
        self.assertEqual(code, 0)
        champs = self.medias()[0]["champs"]
        self.assertEqual((champs["media_type"], champs["video_url"], champs["cover_url"]),
                         ("REELS", IMAGES + "08.mp4", IMAGES + "08.jpg"))

    def test_sans_github_l_echec_met_le_passage_en_erreur(self):
        os.environ.pop("GITHUB_TOKEN")
        self.faux.programmer("element", fois=999)
        code, sortie, _ = self.passer()
        self.assertEqual(code, 1)
        self.assertIn("Ticket non envoyé", sortie)
        self.assertEqual(self.evenements(), ["publication_echec"])

    def test_temps_imparti_les_relances_s_arretent(self):
        self.faux.programmer("element", fois=999)
        with mock.patch.object(publier, "BUDGET", timedelta(seconds=50)):
            code, _, temps = self.passer()
        self.assertEqual(temps.attentes, [10, 30])   # la pause suivante (60 s) dépasserait le temps imparti
        self.assertEqual(self.evenements(), ["publication_echec"])

    def test_erreur_imprevue_masquee_et_sans_effet_sur_les_autres_clients(self):
        autre = os.path.join(self.racine, "clients", "autre")
        shutil.copytree(os.path.join(self.racine, "clients", SLUG), autre)
        client = lire(os.path.join(autre, "client.json"))
        client.update({"slug": "autre", "ig_user_id": "17840000000000002", "secret_jeton": "IG_TOKEN_AUTRE"})
        ecrire(os.path.join(autre, "client.json"), client)
        self.faux.ajouter_compte("17840000000000002", "compte_autre", JETON + "Autre")
        os.environ["SECRETS_JSON"] = json.dumps({"IG_TOKEN_ESSAI": JETON, "IG_TOKEN_AUTRE": JETON + "Autre"})
        d_origine = publier.Passage.executer_post

        def en_panne(passage, client, post, jeton, a_blanc):
            if client["slug"] == "autre":
                raise RuntimeError("panne interne avec access_token=%s dans le message" % jeton)
            return d_origine(passage, client, post, jeton, a_blanc)

        with mock.patch.object(publier.Passage, "executer_post", en_panne):
            code, sortie, _ = self.passer()
        self.assertEqual(code, 1)
        self.assertIn("erreur imprévue (RuntimeError", sortie)
        self.assertIn("access_token=***", sortie)
        self.assertEqual(len(self.medias()), 1)   # « essai », traité après « autre », est bien paru

    def test_un_seul_post_par_client_et_par_passage(self):
        self.regler_client(rattrapage_heures=72)
        calendrier = calendrier_de_test()
        calendrier[1]["date"] = "2027-01-06"
        ecrire(self.chemin("calendrier.json"), calendrier)
        self.passer(maintenant="2027-01-06T18:00:00+01:00")
        self.assertEqual([p["date"] for p in self.publies()], ["2027-01-05"])
        self.passer(maintenant="2027-01-06T18:30:00+01:00")
        self.assertEqual([p["date"] for p in self.publies()], ["2027-01-05", "2027-01-06"])

    def test_calendrier_illisible_signale_sans_bloquer(self):
        ecrire(self.chemin("calendrier.json"), "[ ceci n'est pas du JSON")
        code, _, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), [])
        self.assertEqual([t["title"] for t in self.faux.tickets_ouverts()], ["[essai] Fichiers du client illisibles"])
        ecrire(self.chemin("calendrier.json"), calendrier_de_test())
        code, _, _ = self.passer(maintenant="2027-01-05T18:00:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.tickets_ouverts(), [])
        self.assertEqual(len(self.medias()), 1)

    def test_etat_illisible_bloque_la_publication(self):
        ecrire(self.chemin("etat", "publies.json"), "{ abîmé")
        code, _, _ = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), [])
        self.assertEqual(len(self.faux.tickets_ouverts()), 1)

    def test_panne_de_github_ne_bloque_pas_la_publication(self):
        self.faux.github_en_panne = True
        self.faux.programmer("element", fois=999)
        code, sortie, _ = self.passer()
        self.assertEqual(code, 1)   # pas de ticket possible : le passage en erreur sert d'alerte de secours
        self.assertIn("Ticket impossible", sortie)
        self.assertEqual(self.evenements(), ["publication_echec"])
        self.faux.github_en_panne = False
        self.faux.effacer_pannes()
        code, _, _ = self.passer(maintenant="2027-01-05T18:00:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.medias()), 1)

    def test_fenetre_depassee_avec_incident_ouvert(self):
        self.faux.programmer("element", fois=999)
        self.passer()
        self.faux.effacer_pannes()
        code, _, _ = self.passer(maintenant="2027-01-06T14:17:00+01:00")   # fenêtre fermée à 13:30
        self.assertEqual(self.medias(), [])
        self.assertIn("post_manque", self.evenements())
        self.assertTrue(self.suivi()["incident"]["abandonne"])
        self.assertIn("n'est pas paru", self.faux.tickets[0]["comments"][-1])
        self.assertEqual(len(self.faux.tickets_ouverts()), 1)
        # Le post suivant paraît : le ticket se ferme.
        self.passer(maintenant="2027-01-08T17:30:00+01:00")
        self.assertEqual(self.faux.tickets_ouverts(), [])
        self.assertEqual([p["date"] for p in self.publies()], ["2027-01-08"])

    def test_incident_clos_quand_le_post_est_deplace(self):
        self.faux.programmer("element", fois=999)
        self.passer()
        self.faux.effacer_pannes()
        calendrier = calendrier_de_test()
        calendrier[0]["date"] = "2027-01-07"
        ecrire(self.chemin("calendrier.json"), calendrier)
        self.passer(maintenant="2027-01-05T18:17:00+01:00")
        self.assertEqual(self.faux.tickets_ouverts(), [])
        self.assertNotIn("incident", self.suivi())
        self.passer(maintenant="2027-01-07T17:30:00+01:00")
        self.assertEqual([p["date"] for p in self.publies()], ["2027-01-07"])


# ====================================================================== tests à blanc et demandes

class TestBlancEtDemandes(Base):

    def test_mode_a_blanc(self):
        self.regler_client(actif=False)   # un test à blanc se fait même client suspendu
        code, sortie, _ = self.passer("--a-blanc", "--client", SLUG, "--date", "2027-01-05",
                                      maintenant="2026-12-20T10:00:00+01:00")
        self.assertEqual(code, 0, sortie)
        self.assertEqual(self.faux.cibles(), ["moi", "element", "element", "element", "statut", "statut", "statut",
                                              "carrousel", "statut"])
        self.assertEqual(self.faux.compter("publier"), 0)
        self.assertEqual(self.medias(), [])
        self.assertEqual(self.publies(), [])
        test = lire(self.chemin("etat", "dernier_test.json"))
        self.assertEqual((test["succes"], test["date"], test["nb_images"], test["publie"], test["erreur"]),
                         (True, "2027-01-05", 3, False, ""))
        self.assertIn("jeton accepté, compte @compte_essai", test["etapes"])
        self.assertEqual(self.evenements(), ["test_a_blanc"])

    def test_date_forcee_est_a_blanc_par_defaut(self):
        code, _, _ = self.passer("--client", SLUG, "--date", "2027-01-08")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.compter("publier"), 0)
        self.assertEqual(lire(self.chemin("etat", "dernier_test.json"))["date"], "2027-01-08")

    def test_date_forcee_avec_publier_vraiment(self):
        code, _, _ = self.passer("--client", SLUG, "--date", "2027-01-08", "--publier-vraiment",
                                 maintenant="2027-01-02T09:00:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual([p["date"] for p in self.publies()], ["2027-01-08"])
        self.assertEqual(len(self.medias()), 1)

    def test_a_blanc_sans_date_prend_le_prochain_post(self):
        self.passer("--a-blanc", maintenant="2027-01-06T15:00:00+01:00")
        self.assertEqual(lire(self.chemin("etat", "dernier_test.json"))["date"], "2027-01-08")

    def test_a_blanc_en_echec_ecrit_l_erreur(self):
        self.faux.programmer("carrousel", fois=999, erreur={"message": "Invalid parameter", "code": 100,
                                                            "error_user_msg": "Le format de l'image n'est pas accepté"})
        code, _, _ = self.passer("--a-blanc", "--client", SLUG, "--date", "2027-01-05")
        test = lire(self.chemin("etat", "dernier_test.json"))
        self.assertFalse(test["succes"])
        self.assertIn("Le format de l'image n'est pas accepté", test["erreur"])
        self.assertEqual(self.faux.tickets, [])   # un test n'ouvre jamais de ticket

    def test_a_blanc_avec_story(self):
        self.regler_client(story_auto=True)
        self.passer("--a-blanc", "--client", SLUG, "--date", "2027-01-12")
        self.assertEqual(self.faux.cibles(), ["moi", "image", "statut", "story", "statut"])
        self.assertEqual(self.faux.comptes[IG_ID]["stories"], [])

    def test_demande_test_a_blanc(self):
        ecrire(self.chemin("demandes", "essai-1.json"), {"action": "test_a_blanc", "date": "2027-01-05"})
        code, _, _ = self.passer("--demandes-seulement")   # un post est dû, mais ce passage ne publie pas
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.compter("publier"), 0)
        self.assertEqual(self.faux.compter("liste"), 0)
        self.assertEqual(self.medias(), [])
        self.assertFalse(os.path.exists(self.chemin("demandes", "essai-1.json")))
        test = lire(self.chemin("etat", "dernier_test.json"))
        self.assertEqual((test["succes"], test["demande"], test["date"], test["nb_images"]), (True, "essai-1", "2027-01-05", 3))
        self.assertEqual(self.evenements(), ["test_a_blanc"])

    def test_demande_test_a_blanc_date_absente_du_calendrier(self):
        ecrire(self.chemin("demandes", "t.json"), {"action": "test_a_blanc", "date": "2027-03-03"})
        self.passer("--demandes-seulement")
        test = lire(self.chemin("etat", "dernier_test.json"))
        self.assertFalse(test["succes"])
        self.assertIn("aucun post daté du 2027-03-03", test["erreur"])
        self.assertEqual(self.faux.cibles(), [])

    def test_demande_verifier_jeton(self):
        ecrire(self.chemin("demandes", "jeton.json"), {"action": "verifier_jeton"})
        code, _, _ = self.passer("--demandes-seulement")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), ["moi"])
        self.assertEqual(self.faux.requetes[0]["params"], {"fields": "user_id,username"})
        bilan = lire(self.chemin("etat", "verification_jeton.json"))
        self.assertEqual((bilan["succes"], bilan["compte"], bilan["concordance"]), (True, "compte_essai", True))
        self.assertEqual(bilan["ig_user_id_du_jeton"], IG_ID)
        self.assertFalse(os.path.exists(self.chemin("demandes", "jeton.json")))

    def test_demande_verifier_jeton_d_un_autre_compte(self):
        self.regler_client(ig_user_id="17840000000009999")
        ecrire(self.chemin("demandes", "jeton.json"), {"action": "verifier_jeton"})
        self.passer("--demandes-seulement")
        bilan = lire(self.chemin("etat", "verification_jeton.json"))
        self.assertEqual((bilan["succes"], bilan["compte"], bilan["concordance"]), (False, "compte_essai", False))

    def test_demande_inconnue_refusee(self):
        for nom, contenu in (("a.json", {"action": "publier", "date": "2027-01-05"}),
                             ("b.json", {"action": "publier_vraiment"}),
                             ("c.json", {"date": "2027-01-05"}),
                             ("d.json", "pas du JSON {")):
            ecrire(self.chemin("demandes", nom), contenu)
        code, _, _ = self.passer("--demandes-seulement")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.requetes, [])   # aucune action qui publie par ce canal
        self.assertEqual(self.medias(), [])
        self.assertEqual(glob.glob(self.chemin("demandes", "*.json")), [])
        self.assertEqual(self.evenements(), ["demande_refusee"] * 4)
        self.assertIn("publier", self.journal()[0]["message"])
        self.assertFalse(os.path.exists(self.chemin("etat", "dernier_test.json")))

    def test_demandes_traitees_aussi_par_le_passage_planifie(self):
        ecrire(self.chemin("demandes", "jeton.json"), {"action": "verifier_jeton"})
        self.passer(maintenant="2027-01-05T10:17:00+01:00")
        self.assertTrue(os.path.exists(self.chemin("etat", "verification_jeton.json")))

    def test_declencheur_push_ne_traite_que_les_demandes(self):
        os.environ.update({"EVENEMENT": "push"})
        ecrire(self.chemin("demandes", "jeton.json"), {"action": "verifier_jeton"})
        with mock.patch.object(commun, "synchroniser"), mock.patch.object(commun, "enregistrer"):
            code, _, _ = self.passer("--depuis-workflow")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), ["moi"])   # le post dû à 17:30 n'est pas publié par ce passage

    def test_entrees_du_lancement_manuel(self):
        os.environ.update({"EVENEMENT": "workflow_dispatch", "ENTREE_MODE": "simulation", "ENTREE_CLIENT": SLUG})
        code, sortie, _ = self.passer("--depuis-workflow")
        self.assertEqual((code, self.faux.requetes), (0, []))
        self.assertIn("SIMULATION", sortie)
        os.environ.update({"ENTREE_MODE": "reel", "ENTREE_CLIENT": "../ailleurs"})
        code, sortie, _ = self.passer("--depuis-workflow")
        self.assertEqual(code, 2)
        os.environ.update({"ENTREE_MODE": "reel", "ENTREE_CLIENT": "", "ENTREE_DATE": "2027-01-05"})
        code, sortie, _ = self.passer("--depuis-workflow")
        self.assertEqual((code, self.faux.requetes), (2, []))   # une date forcée demande un client


# ====================================================================== ETAT.md, veille

class TestEtatEtVeille(Base):

    def test_etat_md_inchange_quand_rien_ne_change(self):
        self.passer(maintenant="2027-01-05T10:17:00+01:00")
        chemin = os.path.join(self.racine, "ETAT.md")
        with open(chemin, encoding="utf-8") as f:
            premier = f.read()
        self.assertIn("## Client d'essai (`essai`)", premier)
        self.assertIn("| Publication automatique | active |", premier)
        self.assertIn("| Prochain post | 2027-01-05 à 17:30, « Carrousel de test » |", premier)
        self.assertIn("| Fin du calendrier | 2027-06-01 (4 post(s) à venir) |", premier)
        self.assertIn("| Incident ouvert | aucun |", premier)
        os.utime(chemin, (1, 1))
        code, sortie, _ = self.passer(maintenant="2027-01-05T10:47:00+01:00")
        self.assertEqual(os.path.getmtime(chemin), 1)   # le fichier n'a pas été réécrit
        self.assertNotIn("ETAT.md mis à jour", sortie)
        with open(chemin, encoding="utf-8") as f:
            self.assertEqual(f.read(), premier)

    def test_etat_md_suit_les_publications_et_les_incidents(self):
        self.faux.programmer("element", fois=999)
        self.passer()
        with open(os.path.join(self.racine, "ETAT.md"), encoding="utf-8") as f:
            texte = f.read()
        self.assertIn("| Incident ouvert | oui, post du 2027-01-05, depuis le 2027-01-05 à 17:37", texte)
        self.assertIn("(ticket n° 1)", texte)
        self.faux.effacer_pannes()
        self.passer(maintenant="2027-01-05T18:17:00+01:00")
        with open(os.path.join(self.racine, "ETAT.md"), encoding="utf-8") as f:
            texte = f.read()
        self.assertIn("| Dernier post paru | 2027-01-05 à 18:17 (post du 2027-01-05, « Carrousel de test ») |", texte)
        self.assertIn("| Prochain post | 2027-01-08 à 17:30, « Image de test » |", texte)
        self.assertIn("| Incident ouvert | aucun |", texte)

    def test_etat_md_sans_client(self):
        shutil.rmtree(os.path.join(self.racine, "clients", SLUG))
        self.passer()
        with open(os.path.join(self.racine, "ETAT.md"), encoding="utf-8") as f:
            self.assertIn("Aucun client pour l'instant.", f.read())

    def test_calendrier_bientot_vide_une_seule_fois(self):
        ecrire(self.chemin("calendrier.json"), calendrier_de_test()[:3])
        self.passer(maintenant="2026-12-20T10:17:00+01:00")   # fin le 12/01 : 23 jours
        self.assertEqual(self.faux.tickets, [])
        self.passer(maintenant="2026-12-23T10:17:00+01:00")   # 20 jours
        self.assertEqual([t["title"] for t in self.faux.tickets], ["[essai] Calendrier bientôt vide (dernier post le 2027-01-12)"])
        self.assertIn("@tomhodet", self.faux.tickets[0]["body"])
        for jour in ("24", "25", "26"):
            self.passer(maintenant="2026-12-%sT10:17:00+01:00" % jour)
        self.assertEqual(len(self.faux.tickets), 1)
        self.assertEqual(self.faux.tickets[0]["comments"], [])
        self.assertEqual(self.evenements().count("calendrier_bientot_vide"), 1)
        # Le calendrier est prolongé : le ticket se ferme seul.
        calendrier = calendrier_de_test()[:3]
        calendrier.append({"id": "p005", "date": "2027-03-02", "type": "image", "image_url": IMAGES + "02.jpg",
                           "legende": "Post ajouté pour prolonger le calendrier."})
        ecrire(self.chemin("calendrier.json"), calendrier)
        self.passer(maintenant="2026-12-27T10:17:00+01:00")
        self.assertEqual(self.faux.tickets_ouverts(), [])
        self.assertNotIn("alerte_calendrier", self.suivi())

    def test_pas_d_alerte_de_calendrier_pour_un_client_suspendu(self):
        ecrire(self.chemin("calendrier.json"), calendrier_de_test()[:3])
        self.regler_client(actif=False)
        self.passer(maintenant="2027-01-10T10:17:00+01:00")
        self.assertEqual(self.faux.tickets, [])


# ====================================================================== git

class TestGit(Base):

    def git(self, dossier, *arguments):
        resultat = subprocess.run(["git", "-C", dossier] + list(arguments), capture_output=True, text=True)
        self.assertEqual(resultat.returncode, 0, resultat.stderr)
        return resultat.stdout

    def depot_avec_origine(self):
        """Dépôt nu « origine », et clone superficiel de travail, comme dans GitHub Actions."""
        self.origine = os.path.join(self.tmp, "origine.git")
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", self.origine], check=True)
        self.git(self.racine, "init", "--quiet", "-b", "main")
        self.git(self.racine, "add", "-A")
        self.git(self.racine, "commit", "--quiet", "-m", "Départ")
        self.git(self.racine, "push", "--quiet", "file://" + self.origine, "main")
        self.travail = os.path.join(self.tmp, "travail")
        subprocess.run(["git", "clone", "--quiet", "--depth", "1", "file://" + self.origine, self.travail], check=True)
        self.autre = os.path.join(self.tmp, "autre")
        subprocess.run(["git", "clone", "--quiet", "file://" + self.origine, self.autre], check=True)

    def test_commit_et_push_apres_publication(self):
        self.depot_avec_origine()
        code, sortie, _ = self.passer("--pousser", racine=self.travail)
        self.assertEqual(code, 0, sortie)
        fichiers = self.git(self.origine, "show", "--stat", "--format=%s", "main~1")
        self.assertIn("[essai] post du 2027-01-05 paru", fichiers)
        self.assertIn("clients/essai/etat/publies.json", fichiers)
        self.assertIn("ETAT.md", self.git(self.origine, "show", "--stat", "--format=%s", "main"))
        self.assertEqual(self.git(self.travail, "status", "--porcelain").strip(), "")

    def test_conflit_de_push(self):
        self.depot_avec_origine()

        def pousser_ailleurs(temps):
            # Pendant que le robot attend, quelqu'un pousse un nouveau calendrier.
            if len(temps.attentes) == 1:
                calendrier = calendrier_de_test()
                calendrier.insert(3, {"id": "p005", "date": "2027-02-02", "type": "image", "image_url": IMAGES + "02.jpg",
                                      "legende": "Post ajouté pendant le passage."})
                ecrire(os.path.join(self.autre, "clients", SLUG, "calendrier.json"), calendrier)
                self.git(self.autre, "commit", "--quiet", "-am", "Calendrier prolongé")
                self.git(self.autre, "push", "--quiet", "origin", "main")

        code, sortie, _ = self.passer("--pousser", racine=self.travail,
                                      temps=TempsFictif("2027-01-05T17:30:00+01:00", a_l_attente=pousser_ailleurs))
        self.assertEqual(code, 0, sortie)
        self.assertIn("Le dépôt a bougé", sortie)
        historique = self.git(self.origine, "log", "--format=%s", "main")
        self.assertIn("Calendrier prolongé", historique)
        self.assertIn("[essai] post du 2027-01-05 paru", historique)
        publies = json.loads(self.git(self.origine, "show", "main:clients/essai/etat/publies.json"))
        self.assertEqual(publies[0]["date"], "2027-01-05")
        calendrier = json.loads(self.git(self.origine, "show", "main:clients/essai/calendrier.json"))
        self.assertEqual(len(calendrier), 5)   # le calendrier poussé par l'autre n'est pas écrasé
        self.assertEqual(len(self.medias()), 1)

    def test_demande_supprimee_dans_le_meme_commit_que_le_resultat(self):
        ecrire(self.chemin("demandes", "essai-1.json"), {"action": "test_a_blanc", "date": "2027-01-05"})
        self.depot_avec_origine()
        code, sortie, _ = self.passer("--pousser", "--demandes-seulement", racine=self.travail)
        self.assertEqual(code, 0, sortie)
        dernier = self.git(self.origine, "log", "--format=%H %s", "main").splitlines()
        commit = next(l.split()[0] for l in dernier if "Demande essai/essai-1" in l)
        fichiers = self.git(self.origine, "show", "--name-status", "--format=", commit)
        self.assertIn("D\tclients/essai/demandes/essai-1.json", fichiers)
        self.assertIn("A\tclients/essai/etat/dernier_test.json", fichiers)
        self.assertIn("A\tclients/essai/etat/journal.json", fichiers)

    def test_aucun_commit_quand_rien_ne_change(self):
        self.depot_avec_origine()
        self.passer("--pousser", racine=self.travail, maintenant="2027-01-05T10:17:00+01:00")
        avant = self.git(self.origine, "rev-parse", "main")
        self.passer("--pousser", racine=self.travail, maintenant="2027-01-05T10:47:00+01:00")
        self.passer("--pousser", racine=self.travail, maintenant="2027-01-05T11:17:00+01:00")
        self.assertEqual(self.git(self.origine, "rev-parse", "main"), avant)

    def test_calendrier_pousse_avant_le_passage_est_pris_en_compte(self):
        self.depot_avec_origine()
        ecrire(os.path.join(self.autre, "clients", SLUG, "calendrier.json"), calendrier_de_test()[1:])
        self.git(self.autre, "commit", "--quiet", "-am", "Post du 5 annulé")
        self.git(self.autre, "push", "--quiet", "origin", "main")
        code, _, _ = self.passer("--pousser", racine=self.travail)   # le clone de travail date d'avant l'annulation
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.cibles(), [])


# ====================================================================== jetons

class TestJetons(Base):

    def setUp(self):
        super().setUp()
        dossier = os.path.join(self.tmp, "bin")
        os.makedirs(dossier)
        self.journal_gh = os.path.join(self.tmp, "bin", "faux_gh.json")
        faux_gh = os.path.join(dossier, "gh")
        with open(faux_gh, "w", encoding="utf-8") as f:
            f.write("#!%s\n" % sys.executable + (
                "import json, os, sys\n"
                "ligne = {'args': sys.argv[1:], 'entree': sys.stdin.read(), 'gh_token': os.environ.get('GH_TOKEN', ''),\n"
                "         'secrets_json': 'SECRETS_JSON' in os.environ}\n"
                "with open(os.environ['FAUX_GH_JOURNAL'], 'a') as f:\n"
                "    f.write(json.dumps(ligne) + '\\n')\n"
                "if os.environ.get('FAUX_GH_CODE', '0') != '0':\n"
                "    sys.stderr.write('HTTP 403: Resource not accessible by personal access token\\n')\n"
                "sys.exit(int(os.environ.get('FAUX_GH_CODE', '0')))\n"))
        os.chmod(faux_gh, os.stat(faux_gh).st_mode | stat.S_IEXEC)
        os.environ["PATH"] = dossier + os.pathsep + os.environ["PATH"]
        os.environ["FAUX_GH_JOURNAL"] = self.journal_gh
        os.environ["GH_TOKEN"] = JETON_PAT
        self.faux.jetons_github[JETON_PAT] = "2027-11-30 00:00:00 UTC"

    def renouveler(self, *options, maintenant="2026-12-15T04:23:00+01:00"):
        temps = TempsFictif(maintenant)
        tampon = io.StringIO()
        with contextlib.redirect_stdout(tampon):
            code = renouveler_jetons.principal(["--racine", self.racine] + list(options), temps=temps)
        self.sorties.append(tampon.getvalue())
        return code, tampon.getvalue()

    def appels_gh(self):
        if not os.path.exists(self.journal_gh):
            return []
        with open(self.journal_gh, encoding="utf-8") as f:
            return [json.loads(ligne) for ligne in f if ligne.strip()]

    def jetons_json(self):
        return lire(os.path.join(self.racine, "etat", "jetons.json"))

    def test_renouvellement_avec_un_faux_gh(self):
        code, sortie = self.renouveler()
        self.assertEqual(code, 0, sortie)
        self.assertEqual(self.faux.cibles(), ["rafraichir", "moi"])
        rafraichir = self.faux.requetes[1]
        self.assertEqual(rafraichir["params"], {"grant_type": "ig_refresh_token", "access_token": JETON})
        nouveau = [j for j in self.faux.jetons if j != JETON][0]
        appels = self.appels_gh()
        self.assertEqual(len(appels), 1)
        self.assertEqual(appels[0]["args"], ["secret", "set", "IG_TOKEN_ESSAI", "--repo", "proprio/depot"])
        self.assertEqual(appels[0]["entree"], nouveau)          # la valeur passe par l'entrée standard
        self.assertEqual(appels[0]["gh_token"], JETON_PAT)
        self.assertFalse(appels[0]["secrets_json"])              # gh ne reçoit pas les autres secrets
        self.assertEqual(self.faux.requetes[2]["autorisation"], "Bearer " + nouveau)   # /me avec le nouveau jeton
        etat = self.jetons_json()
        fiche = etat["clients"][SLUG]
        self.assertEqual((fiche["resultat"], fiche["dernier_succes"], fiche["valable_jusqu_au"], fiche["compte"]),
                         ("ok", "2026-12-15T03:23:00Z", "2027-02-13", "compte_essai"))
        self.assertEqual((etat["jeton_github"]["etat"], etat["jeton_github"]["expire_le"]), ("ok", "2027-11-30"))
        self.assertEqual(len(etat["historique"]), 1)
        self.assertNotIn(nouveau, sortie + json.dumps(etat))
        self.assertEqual(self.faux.tickets, [])

    def test_une_ligne_datee_a_chaque_passage(self):
        self.renouveler()
        self.renouveler(maintenant="2027-01-01T04:23:00+01:00")
        self.assertEqual([h["quand"][:10] for h in self.jetons_json()["historique"]], ["2026-12-15", "2027-01-01"])

    def test_etat_md_affiche_le_renouvellement(self):
        self.renouveler()
        self.passer(maintenant="2026-12-15T10:17:00+01:00")
        with open(os.path.join(self.racine, "ETAT.md"), encoding="utf-8") as f:
            texte = f.read()
        self.assertIn("| Jeton Instagram | renouvelé le 2026-12-15, valable jusqu'au 2027-02-13 |", texte)
        self.assertIn("Jeton GitHub `GH_PAT_SECRETS` : valide (expire le 2027-11-30).", texte)

    def test_pas_de_second_renouvellement_dans_les_24_heures(self):
        self.renouveler()
        code, sortie = self.renouveler(maintenant="2026-12-15T15:00:00+01:00")   # relance manuelle le même jour
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.compter("rafraichir"), 1)
        self.assertEqual(len(self.appels_gh()), 1)
        self.assertIn("moins de 24 h", sortie)
        self.assertEqual(len(self.jetons_json()["historique"]), 2)

    def test_jeton_github_bientot_expire(self):
        self.faux.jetons_github[JETON_PAT] = "2026-12-30 00:00:00 UTC"
        code, _ = self.renouveler()
        self.assertEqual(code, 0)   # le renouvellement a quand même lieu
        self.assertEqual(len(self.appels_gh()), 1)
        self.assertEqual([t["title"] for t in self.faux.tickets], ["[depot] Jeton GitHub GH_PAT_SECRETS : expire le 2026-12-30"])
        self.assertIn("@tomhodet", self.faux.tickets[0]["body"])
        # Nouveau jeton GitHub en place : le ticket se ferme.
        self.faux.jetons_github[JETON_PAT] = "2027-12-01 00:00:00 +0000"
        self.renouveler(maintenant="2027-01-01T04:23:00+01:00")
        self.assertEqual(self.faux.tickets_ouverts(), [])

    def test_jeton_github_absent_rien_n_est_renouvele(self):
        os.environ.pop("GH_TOKEN")
        code, _ = self.renouveler()
        self.assertEqual(code, 1)
        self.assertEqual(self.faux.cibles(), [])   # aucun appel à Instagram : le nouveau jeton serait perdu
        self.assertEqual(self.appels_gh(), [])
        self.assertEqual([t["title"] for t in self.faux.tickets], ["[depot] Jeton GitHub GH_PAT_SECRETS absent ou refusé"])
        self.assertEqual(len(self.jetons_json()["historique"]), 1)

    def test_jeton_github_refuse(self):
        os.environ["GH_TOKEN"] = P_PAT + "jetonInconnu0123456789abcdefghij"
        code, _ = self.renouveler()
        self.assertEqual(code, 1)
        self.assertEqual(self.faux.cibles(), [])
        self.assertEqual(self.jetons_json()["jeton_github"]["etat"], "refuse")

    def test_jeton_instagram_perime_ticket_immediat(self):
        os.environ["SECRETS_JSON"] = json.dumps({"IG_TOKEN_ESSAI": JETON_PERIME})
        code, sortie = self.renouveler()
        self.assertEqual(code, 1)
        self.assertEqual(self.appels_gh(), [])
        self.assertEqual([t["title"] for t in self.faux.tickets], ["[essai] Renouvellement du jeton Instagram en échec"])
        self.assertIn("ne fonctionne plus", self.faux.tickets[0]["body"])
        self.assertNotIn("jetonPerime", sortie + self.faux.tickets[0]["body"] + json.dumps(self.jetons_json()))

    def test_premier_echec_tolere_puis_ticket_puis_fermeture(self):
        # Jeton de moins de 24 h : le renouvellement est refusé, mais le jeton marche encore.
        self.faux.programmer("rafraichir", fois=1, erreur={"message": "Unsupported request", "code": 100})
        code, _ = self.renouveler()
        self.assertEqual(code, 1)
        self.assertEqual(self.faux.tickets, [])
        self.assertEqual(self.jetons_json()["clients"][SLUG]["echecs_consecutifs"], 1)
        self.faux.programmer("rafraichir", fois=1, erreur={"message": "Unsupported request", "code": 100})
        self.renouveler(maintenant="2027-01-01T04:23:00+01:00")
        self.assertEqual(len(self.faux.tickets_ouverts()), 1)
        self.assertIn("fonctionne encore", self.faux.tickets[0]["body"])
        code, _ = self.renouveler(maintenant="2027-01-15T04:23:00+01:00")
        self.assertEqual(code, 0)
        self.assertEqual(self.faux.tickets_ouverts(), [])
        self.assertEqual(self.jetons_json()["clients"][SLUG]["echecs_consecutifs"], 0)

    def test_secret_non_ecrit_par_gh(self):
        os.environ["FAUX_GH_CODE"] = "1"
        self.addCleanup(os.environ.pop, "FAUX_GH_CODE", None)
        code, sortie = self.renouveler()
        self.assertEqual(code, 1)
        self.assertEqual(len(self.faux.tickets_ouverts()), 1)
        self.assertIn("n'a pas pu être mis à jour", self.faux.tickets[0]["body"])
        self.assertIn("Resource not accessible", self.jetons_json()["clients"][SLUG]["message"])

    def test_jeton_d_un_autre_compte_jamais_enregistre(self):
        self.regler_client(ig_user_id="17840000000009999")
        code, _ = self.renouveler()
        self.assertEqual(code, 1)
        self.assertEqual(self.appels_gh(), [])

    def test_client_sans_secret_ignore(self):
        os.environ["SECRETS_JSON"] = json.dumps({"github_token": JETON_WORKFLOW})
        code, _ = self.renouveler()
        self.assertEqual(code, 0)
        self.assertEqual((self.faux.cibles(), self.appels_gh(), self.faux.tickets), ([], [], []))
        self.assertEqual(self.jetons_json()["clients"][SLUG]["resultat"], "secret_absent")

    def test_commit_de_jetons_json(self):
        subprocess.run(["git", "-C", self.racine, "init", "--quiet", "-b", "main"], check=True)
        subprocess.run(["git", "-C", self.racine, "add", "-A"], check=True)
        subprocess.run(["git", "-C", self.racine, "commit", "--quiet", "-m", "Départ"], check=True)
        origine = os.path.join(self.tmp, "origine.git")
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", origine], check=True)
        subprocess.run(["git", "-C", self.racine, "remote", "add", "origin", "file://" + origine], check=True)
        subprocess.run(["git", "-C", self.racine, "push", "--quiet", "origin", "main"], check=True)
        code, sortie = self.renouveler("--pousser")
        self.assertEqual(code, 0, sortie)
        message = subprocess.run(["git", "-C", origine, "log", "-1", "--format=%s", "main"], capture_output=True, text=True).stdout
        self.assertIn("Jetons : passage du 2026-12-15", message)

    def test_lecture_de_la_date_d_expiration(self):
        for texte in ("2027-03-01 00:00:00 UTC", "2027-03-01 01:00:00 +0100", "2027-03-01 00:00:00"):
            self.assertEqual(commun.iso(renouveler_jetons.lire_expiration(texte)), "2027-03-01T00:00:00Z", texte)
        self.assertIsNone(renouveler_jetons.lire_expiration(""))


# ====================================================================== secrets

class TestMasquage(Base):

    def test_masquer(self):
        commun._SECRETS_CONNUS.clear()
        court, flux = P_IG + "abc123def456", P_FLUX + "abcdefghijklmnopqrstuv"
        long_, portee = P_IG + "abcdefghijklmnopqrstuvwxyz0123456789", P_PAT + "0123456789abcdefghijklmn"
        texte = commun.masquer("GET https://graph.instagram.com/refresh_access_token?grant_type=ig_refresh_token"
                               "&access_token=%s&x=1 Authorization: Bearer abcdefgh12345678 "
                               "https://x-access-token:%s@example.invalid/a/b %s %s" % (court, flux, long_, portee))
        for interdit in (court, "abcdefgh12345678", flux, long_, portee):
            self.assertNotIn(interdit, texte)
        self.assertIn("access_token=***&x=1", texte)
        self.assertIn("https://***@example.invalid/a/b", texte)
        commun.declarer_secret("valeur-secrete-quelconque")
        self.assertEqual(commun.masquer("avant valeur-secrete-quelconque après"), "avant *** après")

    def test_erreur_reseau_sans_adresse_ni_jeton(self):
        os.environ["API_BASE"] = "http://127.0.0.1:9"   # port fermé : aucune réponse
        ig = commun.Instagram(os.environ["API_BASE"], IG_ID, JETON, TempsFictif("2027-01-05T10:00:00Z"))
        ig.delais = ()
        with self.assertRaises(commun.ErreurAPI) as contexte:
            ig.renouveler()
        self.assertTrue(contexte.exception.passagere)
        self.assertNotIn(JETON, str(contexte.exception))
        self.assertNotIn("access_token", str(contexte.exception))

    def test_reseau_coupe_relances_puis_echec_propre(self):
        os.environ["API_BASE"] = "http://127.0.0.1:9"
        code, sortie, temps = self.passer()
        self.assertEqual(code, 0)
        self.assertEqual(temps.attentes, [10, 30, 60, 120, 240])
        self.assertIn("pas de réponse", self.journal()[-1]["message"])
        self.assertEqual(len(self.faux.tickets_ouverts()), 1)

    def test_redirection_non_suivie(self):
        statut, _, _ = commun.requete_http("GET", self.faux.adresse + "/github/repos/a/b",
                                           {"Authorization": "Bearer inconnu"})
        self.assertEqual(statut, 401)


# ====================================================================== contrôle des calendriers

def faux_jpeg(largeur, hauteur, poids=0):
    """Plus petit fichier que le lecteur de dimensions accepte : SOI, APP0, SOF0, EOI."""
    app0 = b"\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF\x00" + b"\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08" + hauteur.to_bytes(2, "big") + largeur.to_bytes(2, "big") + b"\x03" + b"\x00" * 9
    return b"\xff\xd8" + app0 + sof0 + b"\x00" * poids + b"\xff\xd9"


class TestVerifier(Base):

    def setUp(self):
        super().setUp()
        for nom in ("05.jpg", "05-02.jpg", "05-03.jpg", "08.jpg", "12.jpg", "30.jpg"):
            self.image(nom, 1080, 1350)
        self.image("12-story.jpg", 1080, 1920)

    def image(self, nom, largeur, hauteur, poids=0):
        chemin = self.chemin("images", "2027-01", nom)
        os.makedirs(os.path.dirname(chemin), exist_ok=True)
        with open(chemin, "wb") as f:
            f.write(faux_jpeg(largeur, hauteur, poids))

    def controler(self, *options):
        tampon = io.StringIO()
        with contextlib.redirect_stdout(tampon):
            code = verifier.principal(["--racine", self.racine] + list(options))
        self.sorties.append(tampon.getvalue())
        return code, tampon.getvalue()

    def changer_calendrier(self, fonction):
        calendrier = calendrier_de_test()
        calendrier[0]["alt_text"] = "Texte alternatif."
        resultat = fonction(calendrier)
        ecrire(self.chemin("calendrier.json"), resultat if resultat is not None else calendrier)

    def assertErreur(self, fragment):
        code, sortie = self.controler()
        self.assertEqual(code, 1, sortie)
        self.assertIn(fragment, sortie)

    def test_client_d_exemple_du_depot_valide(self):
        tampon = io.StringIO()
        with contextlib.redirect_stdout(tampon):
            code = verifier.principal(["--racine", DEPOT])
        self.assertEqual(code, 0, tampon.getvalue())
        client = lire(os.path.join(DEPOT, "clients", "_exemple", "client.json"))
        self.assertIs(client["actif"], False)
        calendrier = lire(os.path.join(DEPOT, "clients", "_exemple", "calendrier.json"))
        self.assertEqual(len(calendrier), 3)
        self.assertEqual(sum(1 for p in calendrier if p["type"] == "carrousel"), 1)

    def test_depot_de_test_valide(self):
        self.changer_calendrier(lambda c: None)
        code, sortie = self.controler()
        self.assertEqual(code, 0, sortie)
        self.assertIn("0 erreur(s)", sortie)

    def test_dimensions_lues_dans_le_marqueur_sof(self):
        chemin = self.chemin("images", "2027-01", "05.jpg")
        self.assertEqual(verifier.dimensions_jpeg(chemin), (1080, 1350))
        vraie = os.path.join(DEPOT, "clients", "_exemple", "images", "2027-01", "12-story.jpg")
        self.assertEqual(verifier.dimensions_jpeg(vraie), (1080, 1920))
        with open(chemin, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        with self.assertRaises(ValueError):
            verifier.dimensions_jpeg(chemin)

    def test_erreurs_detectees(self):
        cas = [
            ("JSON invalide", lambda c: "[{"),
            ("un seul post par date", lambda c: c[1].update(date="2027-01-05")),
            ("date croissante", lambda c: c.reverse()),
            ("date invalide", lambda c: c[0].update(date="2027-02-30")),
            ("heure invalide", lambda c: c[0].update(heure="25:00")),
            ("type inconnu", lambda c: c[0].update(type="video")),
            ("légende de 2201 caractères", lambda c: c[1].update(legende="x" * 2201)),
            ("texte alternatif de 1001 caractères", lambda c: c[1].update(alt_text="x" * 1001)),
            ("plus de 30 hashtags dans le premier commentaire", lambda c: c[1].update(premier_commentaire=" ".join("#mot%d" % i for i in range(31)))),
            ("2 à 20 images (1 trouvées)", lambda c: c[0].update(images=c[0]["images"][:1])),
            ("2 à 20 images (21 trouvées)", lambda c: c[0].update(images=c[0]["images"] * 7)),
            ("fichier absent du dépôt", lambda c: c[1].update(image_url=IMAGES + "09.jpg")),
            ("image_url manquant", lambda c: c[1].__delitem__("image_url")),
            ("80 premiers caractères", lambda c: c[1].update(legende=c[2]["legende"])),
            ("location_id doit être vide ou une suite de chiffres", lambda c: c[1].update(location_id="Paris")),
            ("https://", lambda c: c[1].update(image_url="http://exemple.invalid/a.jpg")),
        ]
        for fragment, modification in cas:
            with self.subTest(fragment):
                self.changer_calendrier(modification)
                self.assertErreur(fragment)

    def test_trente_hashtags_acceptes(self):
        self.changer_calendrier(lambda c: c[1].update(premier_commentaire=" ".join("#mot%d" % i for i in range(30))))
        self.assertEqual(self.controler()[0], 0)

    def test_images_incorrectes(self):
        self.changer_calendrier(lambda c: None)
        self.image("08.jpg", 1080, 1080)
        self.assertErreur("1080 x 1080 pixels, attendu 1080 x 1350")
        self.image("08.jpg", 1080, 1350)
        self.image("12-story.jpg", 1080, 1350)
        self.assertErreur("story : 1080 x 1350 pixels, attendu 1080 x 1920")
        self.image("12-story.jpg", 1080, 1920)
        self.image("05-02.jpg", 1080, 1350, poids=8 * 1024 * 1024)
        self.assertErreur("la limite est de 8 Mo")
        self.image("05-02.jpg", 1080, 1350)
        with open(self.chemin("images", "2027-01", "05-03.jpg"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        self.assertErreur("ce n'est pas un fichier JPEG")

    def test_client_json_incomplet_ou_invalide(self):
        self.changer_calendrier(lambda c: None)
        cas = [
            ("clé manquante : fuseau", lambda c: c.pop("fuseau")),
            ("« slug » (autre) doit être le nom du dossier", lambda c: c.update(slug="autre")),
            ("IG_TOKEN_", lambda c: c.update(secret_jeton="IG_TOKEN_essai")),
            ("IG_TOKEN_", lambda c: c.update(secret_jeton="JETON_ESSAI")),
            ("« fuseau » inconnu", lambda c: c.update(fuseau="Europe/Nulle-Part")),
            ("clé actif : type inattendu", lambda c: c.update(actif="oui")),
            ("« ig_user_id » doit être une suite de chiffres", lambda c: c.update(ig_user_id="abc")),
            ("« plage_publication »", lambda c: c.update(plage_publication=["7h", "21h"])),
        ]
        for fragment, modification in cas:
            with self.subTest(fragment):
                self.regler_client()
                client = lire(self.chemin("client.json"))
                modification(client)
                ecrire(self.chemin("client.json"), client)
                self.assertErreur(fragment)
        self.regler_client()

    def test_slug_invalide(self):
        self.changer_calendrier(lambda c: None)
        mauvais = os.path.join(self.racine, "clients", "Mon Client")
        shutil.copytree(os.path.join(self.racine, "clients", SLUG), mauvais)
        self.assertErreur("nom de dossier invalide")

    def test_meme_compte_dans_deux_dossiers(self):
        self.changer_calendrier(lambda c: None)
        double = os.path.join(self.racine, "clients", "double")
        shutil.copytree(os.path.join(self.racine, "clients", SLUG), double)
        client = lire(os.path.join(double, "client.json"))
        client["slug"] = "double"
        ecrire(os.path.join(double, "client.json"), client)
        self.assertErreur("même ig_user_id")

    def test_calendrier_reel_de_reference(self):
        """Le calendrier de production (65 posts) passe le contrôle une fois recopié dans un client."""
        source = "/home/claude/cdm-insta/calendrier"
        if not os.path.exists(os.path.join(source, "calendrier.json")):
            self.skipTest("calendrier de référence absent de cette machine")
        posts = lire(os.path.join(source, "calendrier.json"))
        ancien = "https://raw.githubusercontent.com/tomhodet/cdm-insta/main/calendrier/"
        nouveau = "https://raw.githubusercontent.com/proprio/depot/main/clients/essai/images/"
        texte = json.dumps(posts, ensure_ascii=False).replace(ancien, nouveau)
        ecrire(self.chemin("calendrier.json"), json.loads(texte))
        shutil.rmtree(self.chemin("images"))
        for dossier in sorted(glob.glob(os.path.join(source, "20*"))):
            shutil.copytree(dossier, self.chemin("images", os.path.basename(dossier)))
        code, sortie = self.controler()
        self.assertEqual(code, 0, sortie)


# ====================================================================== Pexels

class TestPexels(Base):

    def setUp(self):
        super().setUp()
        os.environ["PEXELS_API_BASE"] = self.faux.adresse + "/pexels"
        self.faux.cle_pexels = CLE_PEXELS
        self.faux.reponse_pexels = {
            "page": 1, "per_page": 15, "total_results": 2, "next_page": "",
            "photos": [
                {"id": 1001, "width": 4000, "height": 6000, "url": "https://www.pexels.com/photo/plage-1001/",
                 "photographer": "Camille Exemple", "photographer_url": "https://www.pexels.com/@camille", "avg_color": "#778899",
                 "alt": "Plage en hiver", "src": {"original": "https://images.pexels.com/photos/1001/a.jpeg", "large2x": "x"}},
                {"id": 1002, "width": 3000, "height": 4500, "url": "https://www.pexels.com/photo/dune-1002/",
                 "photographer": "Sacha Exemple", "alt": "", "src": {"original": "https://images.pexels.com/photos/1002/b.jpeg"}},
            ]}

    def chercher(self, *options):
        tampon = io.StringIO()
        with contextlib.redirect_stdout(tampon):
            code = recherche_pexels.principal(["--racine", self.racine] + list(options), temps=TempsFictif("2026-12-10T09:00:00Z"))
        self.sorties.append(tampon.getvalue())
        return code, tampon.getvalue()

    def demande(self, nom="plages.json", contenu=None):
        chemin = os.path.join(self.racine, "recherches", "demandes", nom)
        ecrire(chemin, contenu if contenu is not None else
               {"id": "plages-hiver", "requetes": [{"q": "plage hiver", "orientation": "portrait", "par_page": 15}]})
        return chemin

    def test_recherche_avec_reponse_simulee(self):
        os.environ["PEXELS_API_KEY"] = CLE_PEXELS
        chemin = self.demande()
        code, _ = self.chercher()
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(chemin))
        requete = [r for r in self.faux.requetes if r["cible"] == "pexels"][0]
        self.assertEqual(requete["params"], {"query": "plage hiver", "per_page": "15", "page": "1",
                                             "orientation": "portrait", "locale": "fr-FR"})
        self.assertEqual(requete["autorisation"], CLE_PEXELS)
        resultat = lire(os.path.join(self.racine, "recherches", "resultats", "plages-hiver.json"))
        self.assertTrue(resultat["succes"])
        self.assertEqual(resultat["requetes"][0]["total"], 2)
        self.assertEqual(resultat["requetes"][0]["photos"][0],
                         {"id": 1001, "page": "https://www.pexels.com/photo/plage-1001/", "photographe": "Camille Exemple",
                          "largeur": 4000, "hauteur": 6000, "src_original": "https://images.pexels.com/photos/1001/a.jpeg",
                          "alt": "Plage en hiver"})

    def test_secret_absent_message_clair_sans_echec(self):
        chemin = self.demande()
        code, _ = self.chercher()
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(chemin))
        resultat = lire(os.path.join(self.racine, "recherches", "resultats", "plages-hiver.json"))
        self.assertFalse(resultat["succes"])
        self.assertIn("PEXELS_API_KEY", resultat["message"])
        self.assertEqual([r for r in self.faux.requetes if r["cible"] == "pexels"], [])

    def test_cle_refusee_et_demande_invalide(self):
        os.environ["PEXELS_API_KEY"] = "mauvaise-cle-0123456789"
        self.demande()
        self.demande("Autre Demande.json", {"id": "../../etc", "requetes": [{"q": "x"}]})
        code, _ = self.chercher()
        self.assertEqual(code, 0)
        resultat = lire(os.path.join(self.racine, "recherches", "resultats", "plages-hiver.json"))
        self.assertIn("clé Pexels refusée", resultat["requetes"][0]["message"])
        autre = lire(os.path.join(self.racine, "recherches", "resultats", "autre-demande.json"))
        self.assertIn("id invalide", autre["message"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.racine, "recherches", "resultats"))),
                         ["autre-demande.json", "plages-hiver.json"])   # rien n'est écrit hors du dossier


# ====================================================================== workflows

class TestWorkflows(unittest.TestCase):

    def charger(self, nom):
        try:
            import yaml
        except ImportError:
            self.skipTest("module yaml absent")
        with open(os.path.join(DEPOT, ".github", "workflows", nom), encoding="utf-8") as f:
            document = yaml.safe_load(f)
        document["on"] = document.pop(True) if True in document else document.get("on")
        return document

    def test_publier(self):
        flux = self.charger("publier.yml")
        self.assertEqual(flux["on"]["schedule"], [{"cron": "17,47 * * * *"}])
        self.assertEqual(flux["on"]["push"]["paths"], ["clients/*/demandes/*.json"])
        entrees = flux["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(sorted(entrees), ["client", "date", "mode"])
        self.assertEqual(entrees["mode"]["options"], ["simulation", "a-blanc", "reel"])
        self.assertEqual(entrees["mode"]["default"], "simulation")
        self.assertEqual(flux["permissions"], {"contents": "write", "issues": "write"})
        self.assertEqual(flux["concurrency"], {"group": "publier", "cancel-in-progress": False})
        tache = flux["jobs"]["publier"]
        self.assertEqual((tache["runs-on"], tache["timeout-minutes"]), ("ubuntu-latest", 75))
        etape = tache["steps"][-1]
        self.assertEqual(etape["env"]["SECRETS_JSON"], "${{ toJSON(secrets) }}")
        self.assertEqual(etape["run"], "python3 scripts/publier.py --depuis-workflow")

    def test_renouveler_jetons(self):
        flux = self.charger("renouveler-jetons.yml")
        self.assertEqual(flux["on"]["schedule"], [{"cron": "23 3 1,15 * *"}])
        self.assertIn("workflow_dispatch", flux["on"])
        etape = flux["jobs"]["renouveler"]["steps"][-1]
        self.assertEqual(etape["env"]["GH_TOKEN"], "${{ secrets.GH_PAT_SECRETS }}")
        self.assertIn("--pousser", etape["run"])

    def test_verifier_sans_secret(self):
        flux = self.charger("verifier.yml")
        self.assertIn("clients/**", flux["on"]["push"]["paths"])
        self.assertIn("clients/**", flux["on"]["pull_request"]["paths"])
        self.assertEqual(flux["permissions"], {"contents": "read"})
        with open(os.path.join(DEPOT, ".github", "workflows", "verifier.yml"), encoding="utf-8") as f:
            self.assertNotIn("secrets", f.read().replace("Aucun secret", ""))

    def test_recherche_photos(self):
        flux = self.charger("recherche-photos.yml")
        self.assertEqual(flux["on"]["push"]["paths"], ["recherches/demandes/*.json"])
        etape = flux["jobs"]["recherche"]["steps"][-1]
        self.assertEqual(etape["env"], {"PEXELS_API_KEY": "${{ secrets.PEXELS_API_KEY }}"})

    def test_regles_communes(self):
        import re
        autorisees = {"toJSON(secrets)", "github.token", "github.event_name", "inputs.client", "inputs.date",
                      "inputs.mode", "secrets.GH_PAT_SECRETS", "secrets.PEXELS_API_KEY"}
        for chemin in sorted(glob.glob(os.path.join(DEPOT, ".github", "workflows", "*.yml"))):
            with open(chemin, encoding="utf-8") as f:
                texte = f.read()
            nom = os.path.basename(chemin)
            self.assertNotIn("pull_request_target", texte, nom)
            self.assertNotIn("\u2014", texte, nom)
            actions = re.findall(r"uses:\s*(\S+)", texte)
            self.assertTrue(actions and all(re.match(r"^actions/checkout@v\d+$", a) for a in actions), (nom, actions))
            for expression in re.findall(r"\$\{\{\s*(.*?)\s*\}\}", texte):
                self.assertIn(expression, autorisees, nom)
            # Aucune expression dans une commande : les valeurs passent par des variables d'environnement.
            for bloc in re.findall(r"run:\s*(\|\n(?:\s{10,}.*\n?)+|.*)", texte):
                self.assertNotIn("${{", bloc, nom)
            self.assertNotRegex(texte, r"pip3? install", nom)


class TestDepot(unittest.TestCase):
    """Règles de rédaction et de sécurité sur les fichiers du dépôt."""

    def fichiers(self):
        sortie = subprocess.run(["git", "-C", DEPOT, "ls-files"], capture_output=True, text=True).stdout.split()
        return [f for f in sortie if f.endswith((".py", ".md", ".yml", ".json", ".gitignore"))]

    def test_aucun_tiret_long_ni_adresse_personnelle(self):
        import re
        for relatif in self.fichiers():
            with open(os.path.join(DEPOT, relatif), encoding="utf-8") as f:
                texte = f.read()
            if relatif != "tests/test_publication.py":
                self.assertNotIn("\u2014", texte, relatif)
                self.assertNotIn("\u2013", texte, relatif)
            for adresse in re.findall(r"[A-Za-z0-9._+\[\]-]+@[A-Za-z0-9.-]+\.[a-z]{2,}", texte):
                self.assertTrue(adresse.endswith(("@users.noreply.github.com", "@example.invalid")), (relatif, adresse))

    def test_scripts_sans_dependance_externe(self):
        import ast
        permis = set(sys.stdlib_module_names) | {"commun"}
        for nom in ("commun.py", "publier.py", "renouveler_jetons.py", "verifier.py", "recherche_pexels.py"):
            with open(os.path.join(DEPOT, "scripts", nom), encoding="utf-8") as f:
                arbre = ast.parse(f.read())
            for noeud in ast.walk(arbre):
                modules = []
                if isinstance(noeud, ast.Import):
                    modules = [a.name.split(".")[0] for a in noeud.names]
                elif isinstance(noeud, ast.ImportFrom):
                    modules = [(noeud.module or "").split(".")[0]]
                for module in modules:
                    self.assertIn(module, permis, "%s importe %s" % (nom, module))


if __name__ == "__main__":
    unittest.main()
