# Publication Instagram automatique

Ce dépôt publie des posts Instagram à la date et à l'heure prévues, pour plusieurs comptes.
Tout tourne sur GitHub Actions. Il n'y a ni serveur, ni abonnement, ni outil tiers.

Chaque compte a son dossier dans `clients/`. Ce dossier contient un calendrier et des images.
Un robot passe toutes les 30 minutes. Il publie ce qui est dû, puis note ce qu'il a fait.

- Mise en place : voir [INSTALLATION.md](INSTALLATION.md).
- État du jour : voir [ETAT.md](ETAT.md).
- Modèle de client : voir [clients/_exemple](clients/_exemple/LISEZMOI.md).

## Ce que fait le robot

1. Il lit `clients/<slug>/calendrier.json` pour chaque client actif.
2. Un post est dû quand sa date et son heure sont atteintes, dans le fuseau du client.
3. Si un post est dû dans moins de 29 minutes, le robot attend l'heure exacte.
4. Il vérifie deux fois que le post n'est pas déjà paru : dans son propre état, puis sur le compte.
5. Il publie l'image ou le carrousel, puis le premier commentaire, puis la story si elle est prévue.
6. Il écrit le résultat dans `clients/<slug>/etat/` et met à jour `ETAT.md`.

En cas d'erreur passagère d'Instagram, il réessaie seul : 10 s, 30 s, 1 min, 2 min, 4 min.
Si l'erreur dure, il ouvre un ticket et réessaie à chaque passage, pendant 20 heures par défaut.
Un passage n'apparaît en rouge dans l'onglet « Actions » que si le robot n'a pas pu ouvrir ce ticket ou enregistrer son état.

## Lire ETAT.md

`ETAT.md` donne un tableau par client. Il ne change que lorsqu'il y a du nouveau.

| Ligne | Ce qu'elle dit |
|---|---|
| Publication automatique | `active`, ou `suspendue` si `actif` vaut `false`. |
| Dernier post paru | Date et heure réelles de parution, avec la date prévue du post. |
| Prochain post | Le prochain post qui partira. |
| Fin du calendrier | Date du dernier post et nombre de posts restants. |
| Jeton Instagram | Date du dernier renouvellement et date de fin de validité. |
| Dernier test à blanc | Date et résultat du dernier test sans publication. |
| Incident ouvert | `aucun`, ou l'erreur en cours avec le numéro du ticket. |

Le détail des événements est dans `clients/<slug>/etat/journal.json` (200 dernières lignes).

## Suspendre un client

Ouvrez `clients/<slug>/client.json` et passez `"actif"` à `false`.
Plus rien ne paraît pour ce client dès le passage suivant, même si un post était en attente.
Pour reprendre, remettez `true`.

Pour tout arrêter d'un coup : onglet « Actions » (les automatisations), choisissez « Publier » dans la liste de gauche, puis le menu « ... » et « Disable workflow » (désactiver). Le libellé peut différer.

## Annuler un post

Supprimez l'entrée du post dans `clients/<slug>/calendrier.json`, avant l'heure prévue.
Le robot relit le calendrier juste avant de publier. Une suppression faite quelques minutes avant l'heure est donc prise en compte.

Un post déjà paru ne se retire pas d'ici. Supprimez-le dans l'application Instagram.

## Déplacer un post

Changez sa `date` dans `calendrier.json`, et son `heure` si besoin.
Gardez la liste rangée par date, avec un seul post par date.
Les images n'ont pas besoin de changer de nom.

Un post manqué se reprogramme de la même façon : donnez-lui une nouvelle date.

## Tester sans publier

Trois moyens, du plus léger au plus complet.

**Simulation.** Aucun appel à Instagram. Le robot dit ce qu'il ferait.
Onglet « Actions », « Publier », bouton « Run workflow » (lancer), mode `simulation`.

**Test à blanc.** Le robot crée les conteneurs du post chez Instagram et attend qu'ils soient prêts. Il ne publie jamais. C'est le test qui prouve que le jeton, les images et la légende sont acceptés.
Même bouton, mode `a-blanc`, avec le client et la date du post.
Le test fonctionne aussi pour un client suspendu.

**Demande par fichier.** Déposez un fichier dans `clients/<slug>/demandes/`. Le nom est libre, l'extension est `.json`.

```json
{"action": "test_a_blanc", "date": "2027-01-05"}
```

```json
{"action": "verifier_jeton"}
```

Le robot traite la demande en quelques minutes, puis supprime le fichier.
Le résultat est écrit dans `clients/<slug>/etat/dernier_test.json` ou `clients/<slug>/etat/verification_jeton.json`.
Aucune autre action n'est acceptée par ce moyen. Une demande inconnue est refusée et notée au journal.

Le mode `reel` du bouton « Run workflow » publie pour de bon. Avec une date, il publie ce post tout de suite, sans attendre son heure. Il reste sans effet sur un client suspendu.

## Quand un ticket arrive

Le robot ouvre un ticket dans l'onglet « Issues » et vous mentionne. Il n'ouvre qu'un ticket par incident et le ferme seul quand tout est rentré dans l'ordre.

| Titre du ticket | Que faire |
|---|---|
| `[slug] Publication en échec (post du ...)` | Lisez la ligne « Erreur ». Si elle cite le code 190, le jeton est refusé : créez-en un nouveau et remplacez le secret. Sinon, attendez : le robot réessaie toutes les 30 minutes. Si le ticket annonce que le post n'est pas paru, donnez une nouvelle date au post. |
| `[slug] Calendrier bientôt vide` | Le dernier post est dans moins de 21 jours. Préparez la suite. |
| `[slug] Renouvellement du jeton Instagram en échec` | Le ticket dit si le jeton actuel fonctionne encore. Si oui, attendez le passage suivant. Sinon, créez un nouveau jeton et remplacez le secret. |
| `[slug] Fichiers du client illisibles` | Un fichier JSON est abîmé. Le contrôle « Vérifier » de l'onglet « Actions » montre l'erreur. Corrigez le fichier. |
| `[depot] Jeton GitHub GH_PAT_SECRETS ...` | Le jeton GitHub qui met à jour les secrets manque ou expire. Refaites l'étape 2 de `INSTALLATION.md`. |

Remplacer un secret : voir `INSTALLATION.md`, partie « Pour chaque nouveau client ».

## Les fichiers d'un client

```
clients/<slug>/client.json        réglages du compte, sans aucun secret
clients/<slug>/calendrier.json    liste des posts, rangée par date
clients/<slug>/images/AAAA-MM/    JJ.jpg, JJ-02.jpg, ... et JJ-story.jpg
clients/<slug>/demandes/          demandes de test (supprimées une fois traitées)
clients/<slug>/etat/              écrit par le robot : ne pas modifier à la main
```

`client.json` :

| Clé | Rôle |
|---|---|
| `slug` | Nom du dossier : minuscules, chiffres, tirets. |
| `nom` | Nom affiché dans `ETAT.md` et dans les tickets. |
| `actif` | `false` : rien n'est jamais publié. C'est la valeur de départ. |
| `ig_user_id` | Identifiant du compte Instagram professionnel, entre guillemets. |
| `secret_jeton` | Nom du secret GitHub qui contient le jeton : `IG_TOKEN_` puis le slug en majuscules. |
| `fuseau` | Fuseau horaire des dates du calendrier, par exemple `Europe/Paris`. |
| `heure_defaut` | Heure des posts qui n'en précisent pas. |
| `plage_publication` | Heures entre lesquelles le robot a le droit de publier. |
| `rattrapage_heures` | Durée pendant laquelle un post en retard est encore publié. |
| `location_id` | Lieu par défaut (identifiant d'une page Facebook de lieu), ou vide. |
| `story_auto` | `true` : la story d'un post part après lui, s'il a un `story_url`. |
| `alt_text` | `true` : le texte alternatif du calendrier est envoyé. |

Un post de `calendrier.json` :

| Clé | Rôle |
|---|---|
| `date` | `AAAA-MM-JJ`. Un seul post par date. |
| `heure` | Facultatif, `HH:MM`. Sinon `heure_defaut`. |
| `type` | `image`, `carrousel` ou `reel` (expérimental, jamais testé en réel). |
| `image_url` | Adresse de l'image, ou de la première image d'un carrousel. |
| `images` | Carrousel : 2 à 20 adresses, dans l'ordre. |
| `legende` | Texte du post, 2200 caractères au plus. |
| `premier_commentaire` | Facultatif. Les hashtags vont ici, 30 au plus. |
| `alt_text` | Texte alternatif, 1000 caractères au plus. |
| `story_url` | Facultatif. Image de story, 1080 x 1920. |
| `location_id` | Facultatif. Remplace le lieu par défaut du client. |
| `id`, `titre`, `serie` | Facultatifs. Repères pour les humains. |

Les images sont des JPEG de 1080 x 1350 pixels, de moins de 8 Mo.
Leur adresse a la forme `https://raw.githubusercontent.com/<proprietaire>/<depot>/main/clients/<slug>/images/AAAA-MM/JJ.jpg`.

À chaque modification de `clients/`, le contrôle « Vérifier » relit tout : JSON, dates, images présentes, dimensions, longueurs. Une croix rouge dans l'onglet « Actions » signale une erreur à corriger avant l'heure de publication.

Deux posts d'un même client ne doivent pas commencer par les mêmes 80 caractères de légende. Le robot s'en sert pour reconnaître un post déjà paru.

## Recherche de photos

Déposez une demande dans `recherches/demandes/` :

```json
{"id": "plages-hiver", "requetes": [{"q": "plage hiver", "orientation": "portrait", "par_page": 15}]}
```

Le résultat arrive dans `recherches/resultats/plages-hiver.json`. La demande est ensuite supprimée.
Cette fonction demande le secret facultatif `PEXELS_API_KEY`. Sans lui, le résultat contient un message d'explication.

## Sécurité

- Aucun jeton n'est écrit dans ce dépôt. Les jetons vivent dans les secrets GitHub.
- Le robot n'affiche jamais un jeton, ni dans les journaux, ni dans les tickets.
- Les jetons Instagram durent 60 jours. Le robot les renouvelle le 1er et le 15 de chaque mois.
- Ce dépôt est public : n'y mettez ni brief, ni adresse e-mail, ni information privée d'un client.

## Limites connues

- GitHub peut retarder un passage de quelques minutes, ou en sauter un. Le post part alors au passage suivant.
- Le robot publie au plus un post par client et par passage.
- Une story publiée par l'API ne peut porter aucun autocollant (lien, mention, sondage).
- Un lieu refusé par Instagram ne bloque pas le post : il part sans lieu, et le journal le note.
- GitHub désactive les automatisations planifiées d'un dépôt public resté 60 jours sans activité. Chaque publication et chaque renouvellement de jeton ajoutent un commit, ce qui entretient cette activité.
- Une demande par fichier attend la fin du passage en cours. Le résultat peut donc prendre jusqu'à 30 minutes.

## Tests

Les tests n'appellent ni Instagram ni GitHub. Ils utilisent un faux serveur local.

```
python3 -m unittest discover -s tests
python3 scripts/verifier.py
python3 scripts/publier.py --simulation
```
