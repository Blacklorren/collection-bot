# Pronos enrichis, quiz et recherche de cartes

## Pronos

| Règle | Valeur | Réglage |
|---|---|---|
| Bon vainqueur | 50 pts | `POINTS_BON_PRONO` (`cogs/pronostics_cog.py`) |
| Bon écart en plus (1-3, 4-7, 8+) | +25 pts | variable `PRONO_BONUS_ECART` |
| Match de la semaine | ces points x2 | choix automatique, `!vedette <id>` pour changer |
| Série de 3 / 5 / 10 bons pronos | +25 / +50 / +150 pts | `SERIES` (`cogs/pronostics_cog.py`) |

- Les séries ne comptent que les matchs joués depuis `DEBUT_SERIES_PRONOS` (1er janvier
  2027 par défaut). Un prono raté casse la série, un match proposé mais
  sauté aussi : on ne peut pas ne jouer que les matchs sûrs.
- `!setresult` recalcule tout : écart, doublé, et paliers de série déplacés par la correction.
- Le match de la semaine est désigné à partir du lundi, une fois par semaine : les Bleus
  d'abord, sinon le match le plus serré (effectifs les plus proches, d'après la rareté des cartes).
- Le Mondial masculin est ouvert aux pronos, **matchs de la France uniquement**
  (`teams_filter` dans `cogs/events_cog.py`).
- `!cg` et `!classement` sont ouverts à tous ; `/classement_pronos` ajoute sa place et sa série.

## Quiz « Qui suis-je ? »

Un joueur par jour, un indice toutes les 10 minutes, le premier qui écrit le nom gagne un pack.
Il n'y a pas de lancement à la demande : un seul quiz, donc un seul gain, par jour.

| Variable | Défaut | Rôle |
|---|---|---|
| `QUIZ_CHANNEL_ID` | salon des gros tirages | **les membres doivent pouvoir y écrire** ; `0` désactive le quiz quotidien |
| `QUIZ_HEURE` | 20 | heure de Paris du premier indice |
| `QUIZ_INTERVALLE_MIN` | 10 | minutes entre deux indices |
| `QUIZ_PACKS` | 1 | packs du gagnant |

Les indices sont composés à partir de faits, jamais rédigés de tête :

- `data/quiz_joueurs.json` : fiches officielles LNH, par `tools/build_quiz.py` ;
- `data/quiz_wikipedia.json` : joueurs et joueuses célèbres, retraités compris, par
  `tools/build_quiz_wikipedia.py` (liste de noms à compléter dans le script) ;
- `player_clues.json` : anciens joueurs, indices écrits à la main.

Les indices ne donnent ni âge, ni taille, ni année, ni initiales : c'était trop facile. Ils vont
du poste (avec « retraité » ou « en activité » quand c'est sûr) à la ville de naissance ou au
numéro, la nationalité n'arrivant en général qu'au troisième.

Un pays étranger ne revient pas avant 10 autres quiz, et jamais plus de deux Français de suite
(`ECART_PAYS` et `FRANCAIS_DE_SUITE` dans `utils/quiz.py`).

## `/recherche`

Liste les joueurs qui ont la carte en double, en commençant par ceux à qui on peut proposer
un double qui leur manque. Un bouton publie un avis dans le salon (un toutes les 10 minutes).

## Mise en ligne

Après le déploiement, lancer `!sync` : `/recherche` et `/classement_pronos` sont nouvelles.
Les colonnes et tables ajoutées se créent au démarrage.

Tests : `py -3 tools/test_quiz_recherche.py`
