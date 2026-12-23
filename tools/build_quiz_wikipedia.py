# -*- coding: utf-8 -*-
"""Joueurs et joueuses célèbres du quiz, hors LNH et retraités compris.
(OFFLINE, dev only : le bot ne lit que le JSON produit.)

Source : Wikipédia en français. La liste de noms est choisie à la main ; tout le
reste vient des champs structurés des articles (boîte d'information et catégories).
Pour ajouter quelqu'un, mettre le titre de son article dans NOMS et relancer.

Sortie : data/quiz_wikipedia.json (faits + adresse de l'article, pour la source)

    py -3 tools/build_quiz_wikipedia.py
"""
import html
import json
from datetime import date
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SORTIE = os.path.join(ROOT, "data", "quiz_wikipedia.json")
PAUSE = 1.0        # une requête à la fois : l'API répond 429 dès qu'on parallélise
UA = {"User-Agent": "HandballQuizBuilder/1.0 (offline script)"}
# Choisis à la main pour leur notoriété ; les FAITS, eux, viennent tous des articles.
NOMS = """
Nikola Karabatic|Thierry Omeyer|Daniel Narcisse|Jérôme Fernandez|Luc Abalo|Michaël Guigou
Didier Dinart|Bertrand Gille|Guillaume Gille|Joël Abati|Olivier Girault|Cédric Burdet
Jackson Richardson|Stéphane Stoecklin|Bruno Martini|Frédéric Volle|Grégory Anquetil
Patrick Cazal|Guéric Kervadec|Denis Lathoud|Philippe Gardent|Daouda Karaboué|Vincent Gérard
Cédric Sorhaindo|Kentin Mahé|Dika Mem|Ludovic Fabregas|Nedim Remili|Melvyn Richardson
Hugo Descat|Timothey N'Guessan|Mathieu Grébille|William Accambray|Xavier Barachet|Samuel Honrubia
Aymeric Minne|Yanis Lenne|Rémi Desbonnet|Adrien Dipanda|Igor Anic|Guillaume Joli
Allison Pineau|Siraba Dembélé|Amandine Leynaud|Alexandra Lacrabère|Grâce Zaadi|Estelle Nze Minko
Béatrice Edwige|Laura Glauser|Cléopâtre Darleux|Laura Flippes|Pauletta Foppa|Orlane Kanor
Méline Nocandy|Tamara Horacek|Chloé Valentini|Coralie Lassource|Camille Ayglon-Saurina
Véronique Pecqueux-Rolland|Isabelle Wendling|Valérie Nicolas|Raphaëlle Tervel|Stéphanie Cano
Mikkel Hansen|Niklas Landin|Mathias Gidsel|Lasse Svan Hansen|Anders Eggert|Hans Lindberg
Ivano Balić|Domagoj Duvnjak|Igor Vori|Luka Cindrić|Mirza Džomba|Ivan Čupić|Petar Metličić
Uwe Gensheimer|Andreas Wolff|Stefan Kretzschmar|Henning Fritz|Pascal Hens|Johannes Bitter
Ólafur Stefánsson|Guðjón Valur Sigurðsson|Aron Pálmarsson|Magnus Wislander|Stefan Lövgren
Kim Andersson|Andreas Palicka|Sander Sagosen|Bjarte Myrhol|Harald Reinkind
Raúl Entrerríos|Alberto Entrerríos|Joan Cañellas|Julen Aguinagalde|Arpad Šterbik|David Barrufet
Gonzalo Pérez de Vargas|Iker Romero|Víctor Tomás|Daniel Sarmiento|Talant Dujshebaev|Alex Dujshebaev
Filip Jícha|László Nagy|Sławomir Szmal|Karol Bielecki|Dejan Perić|Kiril Lazarov|Uroš Zorman
Momir Ilić|Nora Mørk|Heidi Løke|Stine Bredal Oftedal|Katrine Lunde|Gro Hammerseng|Linn-Kristin Riegelhuth
Cristina Neagu|Anita Görbicz|Bojana Popović|Andrea Lekić|Isabelle Gulldén|Anja Andersen
Eduarda Amorim|Alexandra do Nascimento|Henny Reistad|Camilla Herrem
"""
MOIS = ("janvier février mars avril mai juin juillet août septembre octobre novembre "
        "décembre").split()
TITRES = (("olympique", r"^Championn?e? olympique de handball"),
          ("monde", r"^Championn?e? du monde (français |française )?de handball"),
          ("europe", r"^Championn?e? d'Europe (français |française )?de handball"))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def api(**k):
    url = "https://fr.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "format": "json", "formatversion": 2, "maxlag": 5, **k})
    for essai in range(6):
        time.sleep(PAUSE)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503) or essai == 5:
                raise
            attente = e.headers.get("Retry-After", "")
            attente = int(attente) if attente.isdigit() else 10 * (essai + 1)
            print(f"  {e.code} : pause de {attente} s", flush=True)
            time.sleep(attente)


def tout(**k):
    """Toutes les pages de résultats d'une requête."""
    suite = {}
    while True:
        d = api(**k, **suite)
        if "error" in d:
            raise RuntimeError(d["error"].get("info"))
        yield d.get("query", {})
        if "continue" not in d:
            return
        suite = d["continue"]


def lots(liste, n):
    return [liste[i:i + n] for i in range(0, len(liste), n)]


ALIAS = {}        # titre actuel de l'article -> nom courant demandé


def fiches(titres):
    pages = {}
    for q in tout(redirects=1, prop="revisions|categories", clshow="!hidden", cllimit=500, rvprop="content",
                  rvslots="main", titles="|".join(titres)):
        for r in q.get("redirects", []):
            ALIAS[r["to"]] = r["from"]
        for p in q.get("pages", []):
            d = pages.setdefault(p["title"], {"cats": [], "texte": ""})
            d["cats"] += [c["title"].split(":", 1)[1] for c in p.get("categories", [])]
            if p.get("revisions"):
                d["texte"] = p["revisions"][0]["slots"]["main"]["content"]
    return pages


def propre(t):
    """Wikitexte -> texte : liens résolus, modèles et références retirés."""
    t = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->", "", t, flags=re.S)
    t = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", t)
    # Les modèles sans paramètre (drapeaux) d'abord, puis {{nobr|texte}} -> texte.
    t = re.sub(r"\{\{[^{}|]*\}\}", "", t)
    t = re.sub(r"\{\{(?:nobr|nowrap|lang\|\w+)\|([^{}]*)\}\}", r"\1", t, flags=re.I)
    while re.search(r"\{\{[^{}]*\}\}", t):
        t = re.sub(r"\{\{[^{}]*\}\}", "", t)
    t = re.sub(r"<[^>]+>|'{2,}|[{}]", "", t)
    return re.sub(r"\s+", " ", html.unescape(t)).strip(" ,;")


def champs(texte):
    """Champs de {{Infobox Handballeur}}."""
    i = texte.find("{{Infobox Handballeur")
    if i < 0:
        return {}
    prof, j = 0, i
    while j < len(texte):
        if texte.startswith("{{", j):
            prof += 1; j += 2
        elif texte.startswith("}}", j):
            prof -= 1; j += 2
            if prof == 0:
                break
        else:
            j += 1
    corps = texte[i:j - 2]
    parties = re.split(r"\n\s*\|\s*([a-zà-ÿ' ]+?)\s*=", corps)
    return dict(zip(parties[1::2], parties[2::2]))


def clubs(brut):
    """[[club, début, fin]…] dans l'ordre. Début ou fin inconnus : chaîne vide.

    Un club est reconnu par l'article vers lequel il pointe : « Istres OPH » et
    « Istres PH » sont le même, et prennent le nom le plus récent."""
    out, cibles, noms = [], [], {}
    brut = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->", "", brut or "", flags=re.S)
    brut = re.sub(r"\{\{prêt\}\}|\{\{Lien\|([^{}|]*)[^{}]*\}\}", r"\1", brut)
    for ligne in brut.split("\n"):
        cols = [c.strip() for c in propre(ligne).split("|") if c.strip()]
        if len(cols) < 2:
            continue
        # « 1994-2000 », « 11/2014-03/2015 », « 02-06/2016 », « 01 à 06/2010 »,
        # « Mai 2011 », « depuis 2019 », « -1998 », « ??-1995 »
        annees = re.findall(r"\d{4}", cols[0])
        nom = cols[1]
        if not annees or len(annees) > 2 or re.search(r"\bp\. de\b|à partir", cols[0]) \
                or not re.search(r"[A-Za-zÀ-ÿ]{2}", nom) or len(nom) > 40 or "=" in nom \
                or nom.lower() in ("arrêt", "maternité", "sans club") \
                or int(annees[0]) > date.today().year:
            continue
        debut, fin = annees[0], annees[-1]
        if len(annees) == 1:
            if re.search(r"[-–]\s*$|^depuis", cols[0]):
                fin = ""
            elif re.match(r"\D*[-–]\s*\d{4}$", cols[0]) and not re.search(r"\d\s*[-–]", cols[0]):
                debut = ""
        liens = re.findall(r"\[\[([^\]|]+)", ligne)
        cible = next((l for l in liens if not re.search(r"\d{4}", l)), nom).strip()
        noms[cible] = nom
        cibles.append(cible)
        out.append([nom, debut, fin])
    return [[noms[c], d, f] for c, (_, d, f) in zip(cibles, out)]


# Fiches en retard sur la réalité, vérifiées dans la presse en décembre 2026.
# None : rien de sûr, le quiz ne dit alors ni « retraité » ni « en activité ».
STATUTS = {
    **dict.fromkeys(("Hans Lindberg", "Kim Andersson", "Joan Cañellas", "Cédric Sorhaindo",
                     "Amandine Leynaud", "Stine Bredal Oftedal"), "retraite"),
    **dict.fromkeys(("William Accambray", "Katrine Lunde", "Alexandra do Nascimento", "Heidi Løke",
                     "Coralie Lassource", "Samuel Honrubia", "Nora Mørk"), None),
}


def statut(nom, parcours):
    if nom in STATUTS:
        return STATUTS[nom]
    fin = parcours[-1][2]
    return "actif" if not fin or int(fin) > date.today().year else "retraite"


def extraire(titre, page, alias):
    cats, f = page["cats"], champs(page["texte"])
    if not f or re.search(r"\d{4}", propre(f.get("date de décès", "")) or "") \
            or any(c.startswith("Décès") for c in cats):
        return None
    inter = next((c for c in cats if re.match(r"^Handballeu(r|se) internationale? ", c)), None)
    ne = next((re.match(r"Naissance en (\w+) (\d{4})", c) for c in cats
               if re.match(r"Naissance en (\w+) (\d{4})", c)), None)
    if not inter or not ne or ne.group(1) not in MOIS:
        return None
    femme = inter.startswith("Handballeuse")
    taille = re.search(r"m\s*=\s*([12])[.,](\d\d)", f.get("taille", ""))
    poste = re.split(r"\s+puis\s+|/|,| et | ou |\(|<", propre(f.get("poste", "")))[0].strip().lower()
    entier = re.sub(r"\s*\([^)]*\)$", "", titre)
    lieu = next((c[12:] for c in cats if c.startswith("Naissance à ")), None)
    if lieu:                 # « Paris au XXe siècle », « Pau dans les années 1980 »
        lieu = re.sub(r"\s+(au [XVI]+e siècle|dans les années \d+)$", "", lieu)
    titres = [t for t, motif in TITRES if any(re.match(motif, c) for c in cats)]
    c = clubs(f.get("saison"))
    if not poste or not c or len(poste) > 25 or "entra" in poste:
        return None
    return {"id": "wiki-" + re.sub(r"\W+", "-", titre.lower()).strip("-"),
            "nom": entier, "nom_famille": entier.split(" ", 1)[-1], "femme": femme,
            "alias": [alias] if alias and alias != entier else [],
            "selection": inter.split(" ", 2)[2], "annee": int(ne.group(2)),
            "taille": int(taille.group(1) + taille.group(2)) if taille else None,
            "poste": poste, "lieu": lieu, "titres": titres, "clubs": c,
            "statut": statut(entier, c),
            "source": "https://fr.wikipedia.org/wiki/" + urllib.parse.quote(titre.replace(" ", "_"))}


def main():
    noms = [n.strip() for n in NOMS.replace("\n", "|").split("|") if n.strip()]
    pages = {}
    for lot in lots(noms, 25):
        pages.update(fiches(lot))
        print(len(pages), "fiches lues", flush=True)
    joueurs, rejets = [], []
    for t in sorted(pages):
        j = extraire(t, pages[t], ALIAS.get(t))
        (joueurs.append(j) if j else rejets.append(t))
    with open(SORTIE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(joueurs, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"{len(joueurs)} écrits ({sum(j['femme'] for j in joueurs)} femmes), "
          f"{len(rejets)} rejets : {', '.join(rejets)}")


if __name__ == "__main__":
    main()
