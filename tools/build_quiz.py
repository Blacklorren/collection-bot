# -*- coding: utf-8 -*-
"""Récupère sur lnh.fr les faits qui servent d'indices au quiz « Qui suis-je ? ».
(OFFLINE, dev only : le bot ne lit que le JSON produit.)

Seuls des FAITS sont stockés (nationalité, naissance, taille, club, numéro) ; les
phrases sont composées par utils/quiz.py au moment de jouer, donc l'âge reste juste.
Rien n'est rédigé à la main ni deviné : une donnée absente de la fiche officielle
donne simplement un indice de moins.

Entrée : data/roster_s2.json, cards.json (club de la Saison 1)
Sortie : data/quiz_joueurs.json

    py -3 tools/build_quiz.py            # complète les joueurs manquants
    py -3 tools/build_quiz.py --force    # relit toutes les fiches
"""
import argparse
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SORTIE = os.path.join(ROOT, "data", "quiz_joueurs.json")
FICHE = "https://www.lnh.fr/daikin-starligue/joueurs/"
UA = {"User-Agent": "Mozilla/5.0"}
PAUSE = 0.4

sys.path.insert(0, os.path.join(ROOT, "tools"))
import fetch_lnh_s2 as lnh

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def charge(nom):
    with open(os.path.join(ROOT, nom), encoding="utf-8") as f:
        return json.load(f)


def cle(nom):
    n = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().upper()
    return " ".join(sorted(re.findall(r"[A-Z0-9]+", n)))


def lire_fiche(page):
    """{libellé: valeur} des lignes « col-label / col-value » de la fiche."""
    paires = re.findall(r'<div class="col-label">(.*?)</div>\s*<div class="col-value">(.*?)</div>',
                        page, re.S)
    propre = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()
    return {propre(k).rstrip(" :"): propre(v) for k, v in paires}


def faits(fiche):
    d = {"nationalite": fiche.get("Nationalité") or None, "naissance": None, "taille": None}
    m = re.fullmatch(r"(\d\d)/(\d\d)/(\d{4})", fiche.get("Né le", ""))
    if m and 1975 <= int(m.group(3)) <= 2012:
        d["naissance"] = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.match(r"(\d{3}) cm", fiche.get("Taille", ""))
    if m and 160 <= int(m.group(1)) <= 220:
        d["taille"] = int(m.group(1))
    return d


def telecharger(slug):
    req = urllib.request.Request(FICHE + slug, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as rep:
        return lire_fiche(rep.read().decode("utf-8", "ignore"))


EFFECTIFS = {}


def slug_actuel(r):
    """La LNH renomme parfois l'adresse d'une fiche : on la relit dans l'effectif du club."""
    club = r["club"]
    if club not in EFFECTIFS:
        effectif = lnh.parse_club(club)
        EFFECTIFS[club] = effectif[0] if isinstance(effectif, tuple) else effectif
    nom = lnh.norm(r["nom"])
    effectif = EFFECTIFS[club]
    e = effectif.get(nom) or lnh.subset_match(nom, effectif) or lnh.fuzzy_match(nom, effectif)[1]
    if not e:
        raise LookupError("absent de l'effectif LNH actuel")
    return e["lnh_slug"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    clubs_s1 = {cle(c["nom"]): c["club"] for c in charge("cards.json")
                if c.get("saison", 1) == 1 and c["club"] != "Légendes Starligue"}
    connus = {}
    if os.path.exists(SORTIE) and not args.force:
        connus = {j["id"]: j for j in charge("data/quiz_joueurs.json")}

    sortie, echecs = [], []
    for r in charge("data/roster_s2.json"):
        j = connus.get(r["id"])
        if j is None:
            try:
                try:
                    fiche = telecharger(r["lnh_slug"])
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
                    fiche = telecharger(slug_actuel(r))
                if not fiche:
                    raise ValueError("fiche vide")
                # Un slug qui mènerait à un homonyme se voit au club.
                j = faits(fiche)
                if fiche.get("Club actuel") != r["club"]:
                    print(f"  club LNH « {fiche.get('Club actuel')} » / carte « {r['club']} » : {r['nom']}")
            except Exception as e:
                echecs.append(f"{r['nom']} ({type(e).__name__}: {e})")
                continue
            time.sleep(PAUSE)
        j = {"id": r["id"], "prenom": r["prenom"], "nom_famille": r["nom_famille"],
             "club": r["club"], "poste": r["poste"], "numero": r["numero"],
             "rarete": r["rarete"], "club_s1": clubs_s1.get(cle(r["nom"])),
             "nationalite": j["nationalite"], "naissance": j["naissance"], "taille": j["taille"]}
        sortie.append(j)

    with open(SORTIE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(sortie, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"{len(sortie)} joueurs écrits, {len(echecs)} échec(s)")
    for champ in ("nationalite", "naissance", "taille", "club_s1", "numero"):
        print(f"  sans {champ} : {sum(1 for j in sortie if j[champ] is None)}")
    for e in echecs:
        print("  échec :", e)


if __name__ == "__main__":
    main()
