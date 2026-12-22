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
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Seules les cartes assez connues sont posées : deviner le troisième gardien d'un
# promu à partir de sa taille n'amuse personne.
RARETES_QUIZ = ("Rare", "Épique", "Légendaire")

POSTES = {
    "Gardien": "gardien de but", "Pivot": "pivot", "Demi Centre": "demi-centre",
    "Arrière Gauche": "arrière gauche", "Arrière Droit": "arrière droit",
    "Ailier Gauche": "ailier gauche", "Ailier Droit": "ailier droit",
}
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


def _initiales(*mots):
    return " ".join(f"{p[0].upper()}." for mot in mots for p in re.split(r"[\s-]+", mot) if p)


def indices_joueur(j, aujourdhui=None):
    """Indices du plus vague au plus évident. Un fait manquant est simplement sauté."""
    aujourdhui = aujourdhui or date.today()
    out = []
    physique = []
    if j.get("naissance"):
        n = date.fromisoformat(j["naissance"])
        age = aujourdhui.year - n.year - ((aujourdhui.month, aujourdhui.day) < (n.month, n.day))
        physique.append(f"j'ai {age} ans")
    if j.get("taille"):
        physique.append(f"je mesure {j['taille'] // 100},{j['taille'] % 100:02d} m")
    if physique:
        phrase = " et ".join(physique)
        out.append(phrase[0].upper() + phrase[1:] + ".")
    if j.get("nationalite"):
        out.append(f"Nationalité (fiche LNH) : {j['nationalite']}.")
    out.append(f"Je joue au poste de {POSTES.get(j['poste'], j['poste'].lower())}."
               if not j["poste"].startswith(("Arrière", "Ailier"))
               else f"Je joue au poste d'{POSTES[j['poste']]}.")
    if j.get("club_s1") == j["club"]:
        out.append("J'étais déjà dans le même club sur ma carte de la Saison 1.")
    elif j.get("club_s1"):
        out.append(f"Sur ma carte de la Saison 1, je portais le maillot de {j['club_s1']}.")
    else:
        out.append("Je n'avais pas de carte à mon nom en Saison 1.")
    numero = f", avec le numéro {j['numero']}" if j.get("numero") is not None else ""
    out.append(f"Cette saison, je joue à {j['club']}{numero}.")
    out.append(f"Mes initiales : {_initiales(j['prenom'], j['nom_famille'])}")
    return out


def _periode(debut, fin):
    return f"à partir de {debut}" if not fin else debut if debut == fin else f"{debut}-{fin}"


def indices_wikipedia(j):
    """Mêmes principes, pour un joueur ou une joueuse de data/quiz_wikipedia.json."""
    e = "e" if j["femme"] else ""
    ne = f"Je suis né{e} en {j['annee']}"
    if j.get("taille"):
        ne += f" et je mesure {j['taille'] // 100},{j['taille'] % 100:02d} m"
    out = [ne + ".",
           f"{'Handballeuse internationale' if j['femme'] else 'Handballeur international'} "
           f"{j['selection']}, poste : {j['poste']}."]
    noms = {"olympique": "olympique", "monde": "du monde", "europe": "d'Europe"}
    if j["titres"]:
        out.append(f"À mon palmarès : champion{'ne' if j['femme'] else ''} "
                   + ", ".join(noms[t] for t in j["titres"]) + ".")
    clubs = j["clubs"]
    if len(clubs) > 1:
        out.append(f"L'un de mes premiers clubs : {clubs[0][0]} ({_periode(*clubs[0][1:])}).")
    out.append("Mes clubs : " + ", ".join(f"{n} ({_periode(d, f)})" for n, d, f in clubs) + ".")
    lieu = f"Je suis né{e} à {j['lieu']}. " if j.get("lieu") else ""
    out.append(f"{lieu}Mes initiales : {_initiales(j['nom'])}")
    return out


def charger():
    """{id: {id, nom, reponses, noms_seuls, carte, indices()}}"""
    out = {}
    with open(os.path.join(ROOT, "data", "quiz_joueurs.json"), encoding="utf-8") as f:
        for j in json.load(f):
            if j["rarete"] not in RARETES_QUIZ:
                continue
            out[j["id"]] = {
                "id": j["id"], "nom": _nom_propre(f"{j['prenom']} {j['nom_famille']}"),
                "complets": [normalise(f"{j['prenom']} {j['nom_famille']}")],
                "familles": [normalise(j["nom_famille"])],
                "carte": j["id"], "faits": j,
            }
    with open(os.path.join(ROOT, "player_clues.json"), encoding="utf-8") as f:
        for j in json.load(f):
            cle = "ancien-" + normalise(j["name"]).replace(" ", "-")
            out[cle] = {
                "id": cle, "nom": j["name"],
                "complets": sorted({normalise(n) for n in [j["name"], *j.get("aliases", [])]}),
                "familles": [normalise(j["name"]).split(" ", 1)[-1]],
                "carte": None, "clues": j["clues"],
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
                "wiki": j, "source": j["source"],
            }
    return out


def indices(joueur, aujourdhui=None):
    if "clues" in joueur:
        return joueur["clues"]
    if "wiki" in joueur:
        return indices_wikipedia(joueur["wiki"])
    return indices_joueur(joueur["faits"], aujourdhui)


def choisir(joueurs, historique, rng=random):
    """Un joueur jamais posé ; quand tous y sont passés, parmi la moitié la plus ancienne."""
    dernier = {jid: i for i, jid in enumerate(historique)}
    neufs = [j for j in joueurs if j not in dernier]
    if not neufs:
        neufs = sorted(joueurs, key=lambda j: dernier[j])[:max(1, len(joueurs) // 2)]
    return joueurs[rng.choice(sorted(neufs))]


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
