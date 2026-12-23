# -*- coding: utf-8 -*-
"""Quiz « Qui suis-je ? » : joueurs, indices et vérification des réponses.

Aucune dépendance à Discord, pour rester testable hors ligne (tools/test_quiz.py).
Les faits viennent des fiches officielles de la LNH (tools/build_quiz.py) ; s'y
ajoutent les anciens de player_clues.json, dont les indices sont écrits à la main.
"""
import difflib
import json
import os
import random
import re
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Seules les cartes assez connues sont posées : deviner le troisième gardien d'un
# promu à partir de sa taille n'amuse personne.
RARETES_QUIZ = ("Rare", "Épique", "Légendaire")

POSTES = {
    "Gardien": "gardien de but", "Pivot": "pivot", "Demi Centre": "demi-centre",
    "Arrière Gauche": "arrière gauche", "Arrière Droit": "arrière droit",
    "Ailier Gauche": "ailier gauche", "Ailier Droit": "ailier droit",
}
# Sélection telle que l'écrit Wikipédia -> pays, au même format que les fiches LNH.
PAYS = {
    "français": "France", "française": "France", "espagnol": "Espagne", "norvégien": "Norvège",
    "norvégienne": "Norvège", "croate": "Croatie", "danois": "Danemark", "danoise": "Danemark",
    "allemand": "Allemagne", "suédois": "Suède", "polonais": "Pologne", "brésilienne": "Brésil",
    "hongroise": "Hongrie", "monténégrine": "Monténégro", "roumaine": "Roumanie",
}
# Un pays étranger ne revient pas avant ce nombre de quiz. La France, qui fait plus de
# la moitié des joueurs, est seulement limitée à deux quiz d'affilée.
ECART_PAYS = 10
FRANCAIS_DE_SUITE = 2
# Ce qu'on tolère autour d'un nom : « c'est Porte ? », « je dis Valentin Porte ».
REMPLISSAGE = {"c", "est", "ce", "que", "je", "dis", "pense", "a", "crois", "la", "le",
               "reponse", "peut", "etre", "serait", "si", "alors", "euh", "hmm"}


# Lettres que la décomposition Unicode ne ramène pas à une lettre simple.
LETTRES = str.maketrans({"ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "ł": "l",
                         "Ł": "L", "æ": "ae", "Æ": "AE", "œ": "oe", "þ": "th", "Þ": "Th",
                         "ß": "ss"})


def normalise(texte):
    t = unicodedata.normalize("NFKD", (texte or "").translate(LETTRES)).encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", t))


def _nom_propre(nom):
    return " ".join("-".join(p.capitalize() for p in mot.split("-")) for mot in nom.split())


def indices_joueur(j):
    """Indices du plus vague au plus évident. Un fait manquant est simplement sauté.

    Ni âge ni taille : à eux deux, un moteur de recherche donne le nom."""
    poste = POSTES.get(j["poste"], j["poste"].lower())
    de = "d'" if poste[0] in "aeiou" else "de "
    out = [f"Je joue en Starligue, au poste {de}{poste}."]
    club_s1 = j.get("club_s1")
    if not club_s1:
        out.append("Je n'avais pas de carte à mon nom en Saison 1.")
    elif club_s1 == j["club"]:
        out.append("J'étais déjà dans le même club sur ma carte de la Saison 1.")
    else:
        out.append("J'ai changé de club depuis ma carte de la Saison 1.")
    if j.get("nationalite"):
        out.append(f"Nationalité : {j['nationalite']}.")
    if club_s1 and club_s1 != j["club"]:
        out.append(f"Sur ma carte de la Saison 1, je portais le maillot de {club_s1}.")
    out.append(f"Cette saison, je joue à {j['club']}.")
    if j.get("numero") is not None:
        out.append(f"Mon numéro : {j['numero']}.")
    return out


def _enumere(mots):
    return " et ".join([", ".join(mots[:-1]), mots[-1]] if len(mots) > 1 else mots)


def indices_wikipedia(j):
    """Mêmes principes, pour un joueur ou une joueuse de data/quiz_wikipedia.json.

    Aucune année (naissance, passages en club), et le lieu de naissance à la fin."""
    e = "e" if j["femme"] else ""
    ne = "ne" if j["femme"] else ""
    clubs = list(dict.fromkeys(nom for nom, _, _ in j["clubs"]))
    out = [{"actif": f"Je suis {j['poste']}, toujours en activité.",
            "retraite": f"J'étais {j['poste']}, je suis maintenant retraité{e}.",
            None: f"Mon poste : {j['poste']}."}[j["statut"]]]
    carriere = f"J'ai joué dans {len(clubs)} clubs" if len(clubs) > 1 else "Je n'ai connu qu'un seul club"
    noms = {"olympique": "olympique", "monde": "du monde", "europe": "d'Europe"}
    if j["titres"]:
        carriere += f" et j'ai été champion{ne} {_enumere([noms[t] for t in j['titres']])}"
    out.append(carriere + ".")
    out.append(f"Je suis international{e} {j['selection']}.")
    if len(clubs) > 1:
        out.append(f"L'un de mes premiers clubs : {clubs[0]}.")
        out.append(f"Tous mes clubs : {', '.join(clubs)}.")
    else:
        out.append(f"Mon club : {clubs[0]}.")
    if j.get("lieu"):
        out.append(f"Je suis né{e} à {j['lieu']}.")
    return out


def charger():
    """{id: {id, nom, complets, familles, carte, pays, et ses faits}}"""
    out = {}
    with open(os.path.join(ROOT, "data", "quiz_joueurs.json"), encoding="utf-8") as f:
        for j in json.load(f):
            if j["rarete"] not in RARETES_QUIZ:
                continue
            out[j["id"]] = {
                "id": j["id"], "nom": _nom_propre(f"{j['prenom']} {j['nom_famille']}"),
                "complets": [normalise(f"{j['prenom']} {j['nom_famille']}")],
                "familles": [normalise(j["nom_famille"])],
                "carte": j["id"], "pays": j.get("nationalite"), "faits": j,
            }
    with open(os.path.join(ROOT, "player_clues.json"), encoding="utf-8") as f:
        for j in json.load(f):
            cle = "ancien-" + normalise(j["name"]).replace(" ", "-")
            out[cle] = {
                "id": cle, "nom": j["name"],
                "complets": sorted({normalise(n) for n in [j["name"], *j.get("aliases", [])]}),
                "familles": [normalise(j["name"]).split(" ", 1)[-1]],
                "carte": None, "pays": j["pays"], "clues": j["clues"],
            }
    # Wikipédia : retraités, joueuses, championnats étrangers. Un joueur aussi présent
    # en LNH garde sa carte (montrée à la révélation) mais prend ces indices, plus riches.
    connus = {c: k for k, j in out.items() for c in j["complets"]}
    with open(os.path.join(ROOT, "data", "quiz_wikipedia.json"), encoding="utf-8") as f:
        for j in json.load(f):
            complet = normalise(j["nom"])
            doublon = out.get(connus.get(complet))
            if doublon and "clues" in doublon:
                continue
            if doublon:
                del out[doublon["id"]]
            out[j["id"]] = {
                "id": j["id"], "nom": j["nom"], "complets": [complet] + [normalise(a) for a in j["alias"]],
                "familles": [normalise(n.split(" ", 1)[-1]) for n in [j["nom"], *j["alias"]]],
                "carte": doublon["carte"] if doublon else None,
                "pays": PAYS[j["selection"]],
                "wiki": j,
            }
    return out


def indices(joueur):
    if "clues" in joueur:
        return joueur["clues"]
    if "wiki" in joueur:
        return indices_wikipedia(joueur["wiki"])
    return indices_joueur(joueur["faits"])


def _pays_a_eviter(joueurs, historique):
    recents = [joueurs[j]["pays"] for j in historique[-ECART_PAYS:] if j in joueurs]
    eviter = set(recents) - {"France", None}
    if recents[-FRANCAIS_DE_SUITE:] == ["France"] * FRANCAIS_DE_SUITE:
        eviter.add("France")
    return eviter


def choisir(joueurs, historique, rng=random):
    """Un joueur jamais posé ; quand tous y sont passés, parmi la moitié la plus ancienne.
    On évite les pays vus récemment, sauf s'il ne reste personne d'autre."""
    dernier = {jid: i for i, jid in enumerate(historique)}
    neufs = [j for j in joueurs if j not in dernier]
    if not neufs:
        neufs = sorted(joueurs, key=lambda j: dernier[j])[:max(1, len(joueurs) // 2)]
    eviter = _pays_a_eviter(joueurs, historique)
    varies = [j for j in neufs if joueurs[j]["pays"] not in eviter]
    return joueurs[rng.choice(sorted(varies or neufs))]


def _proche(a, b):
    return a == b or (len(b) >= 6 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.88)


def bonne_reponse(message, joueur):
    """Le message désigne-t-il ce joueur ?

    Nom complet n'importe où dans un message court, ou nom de famille SEUL : sans
    cette restriction, « ferme la porte » ferait gagner le quiz de Valentin Porte.
    Les petites fautes passent sur les noms assez longs."""
    mots = normalise(message).split()
    if not mots or len(mots) > 10:
        return False
    for complet in joueur["complets"]:
        n = len(complet.split())
        if any(_proche(" ".join(mots[i:i + n]), complet) for i in range(len(mots) - n + 1)):
            return True
    # On n'ôte le remplissage qu'en TÊTE : certains noms commencent par « Le » ou « De La ».
    for debut in range(len(mots)):
        if any(_proche(" ".join(mots[debut:]), f) for f in joueur["familles"]):
            return True
        if mots[debut] not in REMPLISSAGE:
            return False
    return False
