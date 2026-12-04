# Installation

Ce guide liste ce qui se fait à la main sur github.com. Tout le reste est automatique.

- La partie A se fait **une seule fois**, à la création du dépôt.
- La partie B se fait **pour chaque nouveau client**.
- La partie C explique comment un test à blanc se lance sans cliquer nulle part.

L'interface de GitHub est en anglais. Les libellés sont cités entre guillemets, suivis de leur sens.
GitHub modifie parfois ses écrans : quand une mention « le libellé peut différer » apparaît, cherchez un intitulé proche.

Règle de base : **un jeton ne s'écrit jamais dans un fichier, un message ou une conversation.** Il se colle uniquement dans la page des secrets de GitHub.

## A. Une seule fois

### Étape 0. Vérifier le dépôt

1. Le dépôt est public et s'appelle comme la clé `depot` de `config.json`. S'il porte un autre nom, corrigez `config.json` et les adresses d'images des calendriers.
2. La clé `mention` de `config.json` contient votre nom de compte GitHub, sans arobase. C'est ce compte que les tickets préviennent.
3. Les tickets sont activés : « Settings » (réglages du dépôt), « General », rubrique « Features », case « Issues » cochée. C'est le cas par défaut.

### Étape 1. Autoriser les automatisations à écrire dans le dépôt

Le robot écrit son état et son journal dans le dépôt. Il lui faut ce droit.

1. Ouvrez le dépôt, puis « Settings » (réglages).
2. Colonne de gauche : « Actions », puis « General ».
3. En bas de page, rubrique « Workflow permissions » (droits des automatisations).
4. Cochez « Read and write permissions » (lecture et écriture).
5. Cliquez sur « Save » (enregistrer).

### Étape 2. Créer le jeton GitHub `GH_PAT_SECRETS`

Les jetons Instagram durent 60 jours. Le robot les renouvelle seul, puis range le nouveau jeton dans les secrets du dépôt. Pour cela, il lui faut un jeton GitHub limité à ce seul droit.

Créer le jeton :

1. Sur github.com, cliquez sur votre photo en haut à droite, puis « Settings » (réglages du compte, pas ceux du dépôt).
2. Tout en bas de la colonne de gauche : « Developer settings » (réglages développeur).
3. « Personal access tokens », puis « Fine-grained tokens » (jetons à portée fine).
4. Bouton « Generate new token » (créer un jeton).
5. « Token name » (nom) : `insta-publication-secrets`.
6. « Expiration » : choisissez la durée la plus longue proposée, un an en général. Le robot vous préviendra par ticket 21 jours avant la fin.
7. « Repository access » (dépôts concernés) : cochez « Only select repositories » (seulement certains dépôts), puis choisissez ce dépôt et lui seul.
8. « Permissions », partie « Repository permissions » (droits sur le dépôt) : trouvez la ligne « Secrets » et choisissez « Read and write » (lecture et écriture). Le libellé peut différer : sur certains écrans, il faut d'abord cliquer sur « Add permissions » (ajouter des droits) et cocher « Secrets ». La ligne « Metadata » passe seule en « Read-only » (lecture seule) : c'est normal. Ne donnez aucun autre droit.
9. Bouton « Generate token » (créer). La valeur s'affiche une seule fois : copiez-la.

Ranger le jeton dans le dépôt :

1. Revenez au dépôt, puis « Settings » (réglages).
2. Colonne de gauche : « Secrets and variables » (secrets et variables), puis « Actions ».
3. Bouton « New repository secret » (nouveau secret du dépôt).
4. « Name » (nom) : `GH_PAT_SECRETS`
5. « Secret » (valeur) : collez le jeton copié.
6. Bouton « Add secret » (ajouter).

Quand ce jeton approche de sa fin, un ticket vous prévient. Refaites alors cette étape : même nom de secret, nouvelle valeur.

### Étape 3. Facultatif : la clé Pexels

Elle sert uniquement à la recherche de photos (`recherches/demandes/`). Sans elle, tout le reste fonctionne.

1. Créez un compte gratuit sur pexels.com, puis demandez une clé à la page « Image & Video API ». Le libellé peut différer.
2. Dans le dépôt : « Settings », « Secrets and variables », « Actions », « New repository secret ».
3. « Name » : `PEXELS_API_KEY`. « Secret » : la clé. « Add secret ».

### Étape 4. Vérifier que les alertes vous arrivent

Le robot vous prévient en vous mentionnant dans un ticket. GitHub envoie alors un e-mail, ou une notification si vous avez l'application mobile GitHub.

1. Cliquez sur votre photo, « Settings », puis « Notifications ».
2. Vérifiez que les mentions (« Participating, @mentions and custom ») arrivent par e-mail ou sur le téléphone. Le libellé peut différer.

## B. Pour chaque nouveau client

Le dossier `clients/<slug>/` est préparé à part : `client.json` avec `actif` à `false`, le calendrier, les images. Il reste trois gestes à faire à la main.

### Étape 1. Créer le jeton Instagram du compte

Le compte Instagram du client doit être un compte professionnel. Le jeton se crée dans le tableau de bord Meta for Developers, avec la connexion Instagram (« Instagram API with Instagram Login »).

1. Ouvrez votre application sur developers.facebook.com.
2. Menu « Instagram », puis « API setup with Instagram login ». Le libellé peut différer.
3. Ajoutez le compte du client (« Add account ») et connectez-vous avec ses identifiants, ou faites-le faire par le client.
4. Cliquez sur « Generate token » (créer le jeton) à côté du compte, et copiez la valeur.

Le jeton doit autoriser la publication et les commentaires (`instagram_business_content_publish` et `instagram_business_manage_comments`). Notez aussi l'identifiant du compte affiché sur cette page : c'est `ig_user_id` dans `client.json`.

### Étape 2. Ranger le jeton dans les secrets du dépôt

1. Dans le dépôt : « Settings », « Secrets and variables », « Actions ».
2. Bouton « New repository secret ».
3. « Name » : le nom indiqué par `secret_jeton` dans `client.json`. Sa forme est `IG_TOKEN_` suivi du slug en majuscules, les tirets devenant des tirets bas. Exemple : le client `villa-des-pins` utilise `IG_TOKEN_VILLA_DES_PINS`.
4. « Secret » : collez le jeton.
5. « Add secret ».

À partir de là, le robot renouvelle ce jeton seul, le 1er et le 15 de chaque mois. Un jeton tout neuf ne peut pas être renouvelé pendant ses premières 24 heures : un premier refus est normal et n'ouvre pas de ticket.

### Étape 3. Tester, puis activer

1. Lancez la vérification du jeton, puis un test à blanc (partie C). Rien n'est publié.
2. Quand `clients/<slug>/etat/dernier_test.json` affiche `"succes": true`, passez `"actif"` à `true` dans `client.json`.
3. Le client apparaît dans `ETAT.md` avec son prochain post.

Si ce compte était déjà publié par un autre outil, arrêtez cet outil avant de passer `actif` à `true`. Un compte ne doit avoir qu'un seul système de publication.

### Remplacer un jeton refusé

Si un ticket annonce un jeton refusé (code 190), refaites les étapes 1 et 2 de cette partie.
Pour l'étape 2, ouvrez le secret existant dans la liste et cliquez sur le crayon (« Update secret », mettre à jour), au lieu d'en créer un nouveau.

## C. Lancer un test sans cliquer

Depuis une conversation Claude, on ne peut pas lancer une automatisation à la main. On peut en revanche pousser des fichiers. Le test se demande donc par un fichier.

1. Vérifier le jeton. Pousser `clients/<slug>/demandes/jeton.json` :

   ```json
   {"action": "verifier_jeton"}
   ```

   Quelques minutes plus tard, `clients/<slug>/etat/verification_jeton.json` donne le nom du compte (`compte`), l'identifiant lu avec le jeton (`ig_user_id_du_jeton`) et dit s'il correspond à `client.json` (`concordance`).

2. Tester un post. Pousser `clients/<slug>/demandes/test.json` :

   ```json
   {"action": "test_a_blanc", "date": "2027-01-05"}
   ```

   Le robot crée les conteneurs de ce post chez Instagram, attend le statut `FINISHED`, et s'arrête là. Le résultat est dans `clients/<slug>/etat/dernier_test.json` : `succes`, `etapes`, `erreur`, `nb_images`. Le champ `demande` reprend le nom du fichier déposé : il prouve que le résultat est bien celui de cette demande.

3. Lire le résultat. Le plus sûr est de récupérer le dépôt (`git pull`) : la demande a disparu et le résultat est là, dans le même commit. L'adresse `raw.githubusercontent.com` du fichier convient aussi, avec un retard possible de quelques minutes.

Délai habituel : moins de 5 minutes. Si un passage de publication est en cours, la demande attend qu'il se termine, 30 minutes au plus.

Vous pouvez aussi lancer ce test à la main : onglet « Actions », « Publier », « Run workflow », mode `a-blanc`, avec le client et la date.

## Pense-bête

| Quoi | Où | Quand |
|---|---|---|
| Droit d'écriture des automatisations | « Settings », « Actions », « General » | Une fois |
| Secret `GH_PAT_SECRETS` | « Settings », « Secrets and variables », « Actions » | Une fois, puis à chaque expiration |
| Secret `PEXELS_API_KEY` (facultatif) | Même page | Une fois |
| Secret `IG_TOKEN_<SLUG>` | Même page | Pour chaque client |
| `actif` à `true` | `clients/<slug>/client.json` | Après un test à blanc réussi |
