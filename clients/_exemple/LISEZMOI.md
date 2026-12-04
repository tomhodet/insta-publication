# Client d'exemple

Ce dossier est un modèle. **Il ne publie jamais.**

- Son nom commence par un tiret bas : le robot refuse de publier pour un tel dossier, quel que soit le réglage.
- `actif` vaut `false` dans `client.json`.
- `ig_user_id` est factice et aucun secret `IG_TOKEN_EXEMPLE` n'existe.

Il sert à deux choses :

1. Montrer le format attendu (`client.json`, `calendrier.json`, dossier `images/AAAA-MM/`).
2. Faire tourner les contrôles (`scripts/verifier.py`) et les tests (`tests/`).

## Créer un nouveau client à partir de ce modèle

1. Copiez ce dossier sous `clients/<slug>` (minuscules, chiffres et tirets, sans tiret bas au début).
2. Dans `client.json`, renseignez `slug`, `nom`, `ig_user_id` et `secret_jeton` (`IG_TOKEN_` suivi du slug en majuscules).
3. Laissez `actif` à `false` tant que le test à blanc n'a pas réussi (voir `INSTALLATION.md`).
4. Remplacez le calendrier et les images. Chaque adresse d'image doit pointer vers `clients/<slug>/images/`.

## Formats

- Images de post : JPEG, 1080 x 1350 pixels, moins de 8 Mo.
- Image de story : JPEG, 1080 x 1920 pixels.
- Noms : `images/AAAA-MM/JJ.jpg`, puis `JJ-02.jpg`, `JJ-03.jpg` pour la suite d'un carrousel, et `JJ-story.jpg`.
