# -*- coding: utf-8 -*-
"""Choix automatique du match de la semaine (points doublés). Sans Discord ni base."""
import unicodedata

# Nom affiché par livescore -> nom du club sur les cartes, quand ils diffèrent.
ALIAS = {"psg": "paris", "provence aix": "aix", "saran loiret": "saran"}
POIDS_RARETE = {"Commun": 1, "Peu Commun": 2, "Rare": 4, "Épique": 8, "Légendaire": 16}


def cle(nom):
    n = unicodedata.normalize("NFKD", nom or "").encode("ascii", "ignore").decode().lower()
    n = " ".join(n.replace("-", " ").split())
    return ALIAS.get(n, n)


def force_des_clubs(cartes):
    """Force d'un effectif = somme des raretés de ses cartes."""
    forces = {}
    for c in cartes:
        k = cle(c["club"])
        forces[k] = forces.get(k, 0) + POIDS_RARETE.get(c["rarete"], 0)
    return forces


def choisir(matchs, forces):
    """Le match le plus SERRÉ : celui où les deux effectifs sont les plus proches.

    L'écart est relatif (force du plus faible / force du plus fort) : en points bruts,
    deux petits effectifs paraîtraient toujours plus proches que deux gros. À égalité,
    les effectifs les plus forts, puis le match le plus tardif, pour laisser le temps de
    pronostiquer. Les Bleus passent devant : leurs adversaires n'ont pas de cartes."""
    def note(m):
        a, b = cle(m["equipe1"]), cle(m["equipe2"])
        fa, fb = forces.get(a, 0), forces.get(b, 0)
        return ("france" in (a, b), min(fa, fb) / max(fa, fb, 1), fa + fb, str(m["date_match"]))
    return max(matchs, key=note) if matchs else None
