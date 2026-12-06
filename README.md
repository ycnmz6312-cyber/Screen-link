# ScreenLink
Afficher l'écran du PC sur un téléphone/tablette Android (USB ou Wi-Fi), avec audio et contrôle tactile.

## Build
Pousser sur GitHub -> onglet Actions -> "Build ScreenLink" -> artefacts :
- `ScreenLink-Android-APK` (APK à installer)
- `ScreenLink-PC-Windows` (dossier ScreenLink/ avec ScreenLink.exe, ffmpeg et adb inclus)
Un tag `v1.0` publie aussi une Release GitHub.

## Utilisation
1. PC : lancer ScreenLink.exe (autoriser le pare-feu pour le Wi-Fi). Le PIN et l'IP s'affichent.
2. USB : activer "Débogage USB" sur le téléphone, brancher, accepter la clé RSA. Choisir "USB" dans l'app.
3. Wi-Fi : choisir "Wi-Fi", "Chercher le PC" (ou entrer l'IP) + PIN.
4. Régler résolution / Hz (0 = auto) / qualité 0-100 / débit auto / codec auto / audio / lecture seule ou tactile -> Se connecter.
Tactile : 1 doigt = souris (glisser = drag), 2 doigts glisser = molette, tap à 2 doigts = clic droit.
⚙ en haut à gauche (ou bouton Retour) = retour aux réglages.

## Mode automatique USB
Lancer ScreenLink.exe sur le PC une fois, puis brancher le téléphone (débogage USB activé) : l'app s'installe si besoin, l'écran se réveille, l'app s'ouvre et affiche le PC toute seule, avec les derniers réglages utilisés.
