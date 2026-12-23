# -*- coding: utf-8 -*-
"""Tests hors-ligne : pronos enrichis (écart, vedette, séries), quiz, /recherche.

discord.py n'est pas requis : un faux module minimal permet d'importer les vrais cogs.

    py -3 tools/test_quiz_recherche.py
"""
import asyncio
import os
import random
import re
import sys
import tempfile
import types
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
for k in ("DEBUT_SERIES_PRONOS", "DEBUT_SAISON_PRONOS"):
    os.environ.pop(k, None)


# --- Faux discord -----------------------------------------------------------
class Souple(type):
    def __getattr__(cls, nom):
        if nom.startswith("__"):
            raise AttributeError(nom)
        return Faux()
    def __getitem__(cls, k): return cls


class Faux(metaclass=Souple):
    """Absorbe tout : attributs, appels. Un décorateur rend la fonction telle quelle."""
    def __init__(self, *a, **k): self.__dict__.update(k)
    def __init_subclass__(cls, **k): pass
    def __getattr__(self, nom):
        if nom.startswith("__"):
            raise AttributeError(nom)
        return Faux()
    def __call__(self, *a, **k):
        if len(a) == 1 and not k and callable(a[0]) and not isinstance(a[0], Faux):
            return a[0]
        return Faux()


class Embed:
    def __init__(self, title=None, description=None, color=None, timestamp=None):
        self.title, self.description, self.fields, self.footer = title, description, [], None
    def set_footer(self, text=None): self.footer = text
    def set_image(self, url=None): self.image = url
    def add_field(self, name=None, value=None, inline=True): self.fields.append((name, value))


def decorateur(*a, **k):
    def pose(f):
        for nom in ("before_loop", "autocomplete", "error"):
            setattr(f, nom, decorateur)
        f.start = f.cancel = lambda *a: None
        return f
    return pose


def decorateur_direct(f):
    return f


def loop(*a, **k):
    def pose(f):
        f.before_loop = decorateur_direct
        f.start = f.cancel = lambda *a: None
        return f
    return pose


class Cog:
    listener = staticmethod(decorateur)


class Vue:
    def __init__(self, timeout=None): self.children = []
    def add_item(self, i): self.children.append(i)


discord = types.ModuleType("discord")
discord.__getattr__ = lambda nom: Faux
discord.Embed = Embed
discord.ui = types.SimpleNamespace(View=Vue, Button=Faux, Select=Faux, Modal=Faux, TextInput=Faux,
                                   button=decorateur, select=decorateur, Item=Faux)
discord.HTTPException = type("HTTPException", (Exception,), {})
app = types.ModuleType("discord.app_commands")
app.command = app.describe = app.choices = app.default_permissions = decorateur
app.check = decorateur
app.Choice = Faux
app.CheckFailure = Exception
app.__getattr__ = lambda nom: Faux
ext = types.ModuleType("discord.ext")
cmds = types.ModuleType("discord.ext.commands")
cmds.Cog, cmds.command, cmds.has_permissions = Cog, decorateur, decorateur
cmds.__getattr__ = lambda nom: Faux
taches = types.ModuleType("discord.ext.tasks")
taches.loop = loop
ext.commands, ext.tasks, discord.app_commands, discord.ext = cmds, taches, app, ext
sys.modules.update({"discord": discord, "discord.app_commands": app, "discord.ext": ext,
                    "discord.ext.commands": cmds, "discord.ext.tasks": taches})
for nom in ("aiohttp",):
    try:
        __import__(nom)
    except ImportError:
        sys.modules[nom] = types.ModuleType(nom)
for nom in ("album_generator", "card_renderer"):       # rendu d'images : hors sujet ici
    sys.modules["utils." + nom] = types.ModuleType("utils." + nom)
import utils
utils.album_generator = sys.modules["utils.album_generator"]
utils.card_renderer = sys.modules["utils.card_renderer"]

import database
TMP = tempfile.mkdtemp(prefix="quiz_")
database.DATA_DIR, database.DB_NAME = TMP, os.path.join(TMP, "t.db")
database.initialize_database()
database.initialize_database()          # migrations rejouables

from utils import quiz, vedette
from cogs import pronostics_cog as P, quiz_cog as Q, trade_cog as T

ECHECS = []


def verifie(nom, cond, detail=""):
    print(("  ok   " if cond else "  ECHEC ") + nom + ("" if cond else f"  | {detail}"))
    if not cond:
        ECHECS.append(nom)


DEPART = database.get_user_data(999)["points"]       # solde d'un nouveau joueur


def pts(uid):
    return database.get_user_data(uid)["points"] - DEPART


N = [0]


def match(jour, competition="Starligue", eq=("A", "B")):
    N[0] += 1
    database.create_match(None, f"e{N[0]}", None, *eq, jour, competition=competition)
    return database.get_match_by_event_id(f"e{N[0]}")["id"]


def regle(mid, score):
    return database.settle_match_result(mid, database.resultat_from_score(score), score, 50,
                                        bonus_ecart=25, series=P.SERIES)


J = datetime(2027, 1, 4, 19, tzinfo=timezone.utc)

print("\n[1] Écart et match vedette")
verifie("tranches", [database.tranche_from_score(s) for s in ("31-30", "27-30", "30-26", "20-27", "30-22", "9-9", "x")]
        == ["1-3", "1-3", "4-7", "4-7", "8+", None, None])
vieux = datetime(2026, 12, 20, 19, tzinfo=timezone.utc)      # avant les séries
m = match(vieux)
for uid, prono, ecart in ((1, "1", "1-3"), (2, "1", "8+"), (3, "2", "1-3"), (4, "1", None)):
    database.save_or_update_pronostic(uid, m, prono)
    if ecart:
        database.save_ecart(uid, m, ecart)
regle(m, "30-28")
verifie("vainqueur + écart, vainqueur seul, perdant, sans écart", [pts(u) for u in (1, 2, 3, 4)] == [75, 50, 0, 50])
verifie("rejouer ne paie rien", regle(m, "30-28") == {"credites": 0, "debites": 0} and pts(1) == 75)
regle(m, "30-22")
verifie("correction d'écart seul : le bonus change de main", [pts(u) for u in (1, 2)] == [50, 75])
regle(m, "20-22")
verifie("correction de vainqueur : tout est repris", [pts(u) for u in (1, 2, 3, 4)] == [0, 0, 75, 0])
m = match(vieux)
database.set_vedette(m, date(2026, 12, 14), date(2026, 12, 21))
database.save_or_update_pronostic(5, m, "1"); database.save_ecart(5, m, "1-3")
regle(m, "30-29")
verifie("vedette : (50 + 25) x 2", pts(5) == 150, pts(5))

print("\n[2] Séries")
ids = [match(J + timedelta(days=i)) for i in range(5)]
for mid in ids:
    database.save_or_update_pronostic(10, mid, "1")
for mid in ids[:2]:
    regle(mid, "30-20")
verifie("deux bons : pas de bonus", pts(10) == 100)
regle(ids[2], "30-20")
verifie("3e bon : palier 3", pts(10) == 175, pts(10))
regle(ids[3], "30-20"); regle(ids[4], "30-20")
verifie("5e bon : palier 5", pts(10) == 325 and database.get_serie(10) == 5, pts(10))
regle(ids[0], "20-30")
verifie("1er résultat corrigé : les paliers suivants se déplacent", pts(10) == 4 * 50 + 25, pts(10))
verifie("série recalculée", database.get_serie(10) == 4)
regle(ids[0], "30-20")
verifie("retour au résultat d'origine : même solde", pts(10) == 325, pts(10))
# Joueur 11 : 3 bons autour d'un match proposé qu'il a sauté, réglé en RETARD.
base = J + timedelta(days=20)
sautes = [match(base + timedelta(days=i)) for i in range(4)]
for mid in sautes:
    database.save_prono_message(mid, mid, 1)
for i in (0, 2, 3):
    database.save_or_update_pronostic(11, sautes[i], "1")
    regle(sautes[i], "30-20")
verifie("sauté mais pas encore réglé : palier 3 versé", pts(11) == 175, pts(11))
regle(sautes[1], "30-20")
verifie("match sauté : la série casse et le palier est repris",
        pts(11) == 150 and database.get_serie(11) == 2, pts(11))
regle(sautes[1], "30-20")
verifie("rejouer ne change rien", pts(11) == 150)
for lb in (database.get_general_leaderboard(50, limit=None),):
    d = {r["user_id"]: r["total_points"] for r in lb}
    verifie("classement = soldes, bonus compris", all(d.get(u, 0) == pts(u) for u in (1, 2, 3, 4, 5, 10)), d)
verifie("filtre de compétition insensible à la casse",
        len(database.get_general_leaderboard(50, competition="starligue")) > 0)

print("\n[3] Match de la semaine")
cartes = T.load_cards_data()
forces = vedette.force_des_clubs([c for c in cartes if c.get("saison") == 2])
livescore = ("Caen", "Cesson Rennes", "Chambéry", "Chartres", "Dunkerque", "Limoges", "Montpellier",
             "Nantes", "Nîmes", "PSG", "Provence Aix", "Saint-Raphaël", "Saran Loiret", "Sélestat",
             "Toulouse", "Tremblay")
verifie("les 16 clubs de livescore sont reconnus", all(vedette.cle(c) in forces for c in livescore))
f = lambda a, b, d="2027-01-01": {"equipe1": a, "equipe2": b, "date_match": d}
verifie("un match serré entre petits l'emporte sur un gros match déséquilibré",
        vedette.choisir([f("PSG", "Toulouse"), f("Caen", "Saran Loiret")], forces)["equipe1"] == "Caen")
verifie("à écart égal, les effectifs les plus forts",
        vedette.choisir([f("A", "B"), f("C", "D")], {"a": 10, "b": 10, "c": 50, "d": 50})["equipe1"] == "C")
verifie("serré plutôt que gros contre petit",
        vedette.choisir([f("PSG", "Caen"), f("Nantes", "Montpellier")], forces)["equipe1"] == "Nantes")
verifie("les Bleus d'abord, le plus tardif à égalité",
        vedette.choisir([f("France", "Koweit", "2027-01-14"), f("France", "Brésil", "2027-01-16"),
                         f("PSG", "Nantes")], forces)["equipe2"] == "Brésil")
verifie("aucun match", vedette.choisir([], forces) is None)


class Salon:
    def __init__(self, cid): self.id, self.envois = cid, []
    async def send(self, content=None, embed=None, **k):
        self.envois.append(embed or content)
        return types.SimpleNamespace(id=len(self.envois), jump_url="lien", add_reaction=self.rien)
    async def rien(self, *a): pass


class Bot:
    def __init__(self): self.salon, self.cogs = Salon(77), {}
    def get_channel(self, cid): return self.salon
    def get_cog(self, nom): return self.cogs.get(nom)


bot = Bot()
bot.cogs["EventsCog"] = types.SimpleNamespace(DISCORD_COMPETITIONS_NAMES=["Starligue", "Mondial Masculin"])
prono = P.PronosticsCog.__new__(P.PronosticsCog)
prono.bot = bot
futur = datetime.now(timezone.utc) + timedelta(days=1)
fm = match(futur, "Mondial Masculin", ("France", "Brésil"))
debut, fin = prono._semaine(futur.date())
asyncio.run(prono._designer_vedette(database.get_match_by_id(fm), debut, fin))
verifie("vedette enregistrée et annoncée", database.get_vedette_between(debut, fin)["id"] == fm
        and "France vs Brésil" in bot.salon.envois[-1].description)
asyncio.run(prono.create_prono_message(bot.salon, {"id": fm, "equipe1": "France", "equipe2": "Brésil",
                                                   "date_match": futur}))
verifie("un prono posté ensuite porte la mention doublée", "doublés" in bot.salon.envois[-1].description)


class Reponse:
    def __init__(self): self.texte = None
    async def send_message(self, texte=None, **k): self.texte, self.k = texte, k


def clic(uid, custom_id):
    r = Reponse()
    it = types.SimpleNamespace(type="component", data={"custom_id": custom_id}, response=r,
                               user=types.SimpleNamespace(id=uid), guild=None)
    asyncio.run(prono.on_interaction(it))
    return r.texte


discord.InteractionType = types.SimpleNamespace(component="component")
verifie("clic sur l'écart sans vainqueur : prévenu", "vainqueur avec une réaction" in clic(20, f"pronos:ecart:{fm}:4-7"))
database.save_or_update_pronostic(20, fm, "1")
verifie("clic sur l'écart avec vainqueur", "**France** de **8+**" in clic(20, f"pronos:ecart:{fm}:8+"))
database.close_match_pronostics(fm)
verifie("clic après fermeture refusé", "fermés" in clic(20, f"pronos:ecart:{fm}:1-3"))

print("\n[4] Quiz : données et réponses")
joueurs = quiz.charger()
print(f"       {len(joueurs)} joueurs, dont {sum('wiki' in j for j in joueurs.values())} de Wikipédia")
verifie("chaque joueur a 4 indices ou plus", all(len(quiz.indices(j)) >= 4 for j in joueurs.values()),
        [j["nom"] for j in joueurs.values() if len(quiz.indices(j)) < 4])
fuites = [j["nom"] for j in joueurs.values()
          if any(f" {n} " in f" {quiz.normalise(t)} " for t in quiz.indices(j) for n in j["familles"]) or
          any(c in quiz.normalise(t) for t in quiz.indices(j) for c in j["complets"])]
verifie("aucun indice ne contient le nom", not fuites, fuites)
verifie("tout joueur est trouvable par son nom complet et son nom seul",
        all(quiz.bonne_reponse(j["nom"], j) and all(quiz.bonne_reponse(n, j) for n in j["familles"]) for j in joueurs.values()),
        [j["nom"] for j in joueurs.values() if not (quiz.bonne_reponse(j["nom"], j) and all(quiz.bonne_reponse(n, j) for n in j["familles"]))])
verifie("indices tenant dans un embed", all(sum(map(len, quiz.indices(j))) < 3500 for j in joueurs.values()))
porte = next(j for j in joueurs.values() if j["complets"] == ["valentin porte"])
for texte, attendu in (("Porte", True), ("c'est Porte ?", True), ("VALENTIN PORTE !!", True),
                       ("valentin portes", True), ("je dis Valentin Porte", True),
                       ("ferme la porte", False), ("la porte est ouverte", False), ("Valentin", False),
                       ("", False), ("je vais valentin porte " * 4, False)):
    verifie(f"« {texte[:30]} » -> {attendu}", quiz.bonne_reponse(texte, porte) == attendu)
DEUX = {"a": {"pays": "France"}, "b": {"pays": "France"}}
verifie("pas de répétition tant qu'il reste des joueurs",
        quiz.choisir(DEUX, ["a"]) is DEUX["b"] and quiz.choisir(DEUX, ["a", "b"]) is DEUX["a"])
revelateurs = [(j["nom"], t) for j in joueurs.values() if "clues" not in j for t in quiz.indices(j)
               if re.search(r"\b(19|20)\d\d\b|\d,\d\d m|\d ans", t)]
verifie("ni année, ni taille, ni âge", not revelateurs, revelateurs[:3])
textes = [t for j in joueurs.values() for t in quiz.indices(j)]
verifie("ni initiales, ni Wikipédia dans les indices",
        not [t for t in textes if "initiales" in t.lower() or "wikip" in t.lower() or "fiche" in t.lower()])
verifie("ville de naissance jamais dans les 3 premiers indices",
        not any(t.startswith("Je suis né") for j in joueurs.values() for t in quiz.indices(j)[:3]))
verifie("chaque joueur a un pays", all(j["pays"] for j in joueurs.values()))
croates = [i for i, j in joueurs.items() if j["pays"] == "Croatie"][:2]
verifie("après deux Croates, pas de troisième",
        all(quiz.choisir(joueurs, croates)["pays"] != "Croatie" for _ in range(300)))
pire_ecart, pire_suite = 99, 0
for graine in range(30):
    rng, hist = random.Random(graine), []
    for _ in range(90):                                     # trois mois de quiz
        hist.append(quiz.choisir(joueurs, hist, rng)["id"])
    pays = [joueurs[i]["pays"] for i in hist]
    suite = 0
    for i, p in enumerate(pays):
        suite = suite + 1 if p == "France" else 0
        pire_suite = max(pire_suite, suite)
        if p != "France" and p in pays[:i]:
            pire_ecart = min(pire_ecart, i - max(k for k in range(i) if pays[k] == p))
print(f"       sur 3 mois : même pays étranger à {pire_ecart} quiz d'écart au moins, {pire_suite} Français de suite au plus")
verifie("nationalités variées sur trois mois", pire_ecart > quiz.ECART_PAYS and pire_suite <= quiz.FRANCAIS_DE_SUITE)

mork = next(j for j in joueurs.values() if j["nom"] == "Nora Mørk")
verifie("lettres étrangères tapées au clavier français", quiz.bonne_reponse("mork", mork))

print("\n[5] Quiz : déroulé")


async def deroule():
    cog = Q.QuizCog.__new__(Q.QuizCog)
    cog.bot, cog.joueurs, cog.partie = bot, joueurs, None
    salon = bot.salon
    salon.envois.clear()
    t = Q.PARIS.localize(datetime(2027, 1, 5, 19, 59)).astimezone(timezone.utc)
    await cog._tick(t)
    verifie("rien avant l'heure", not salon.envois)
    t += timedelta(minutes=1)
    await cog._tick(t)
    verifie("à l'heure : premier indice", len(salon.envois) == 1 and cog.partie)
    await cog._tick(t + timedelta(minutes=5))
    verifie("pas d'indice avant l'intervalle", len(salon.envois) == 1)
    await cog._tick(t + timedelta(minutes=10))
    verifie("deuxième indice", salon.envois[-1].description.count("\n") == 1)
    reprise = dict(database.quiz_en_cours())
    verifie("redémarrage : la partie reprend au même indice",
            reprise["indices"] == 2 and reprise["joueur_id"] == cog.partie["joueur_id"])
    joueur = joueurs[cog.partie["joueur_id"]]

    def msg(texte, uid=30, salon_id=77):
        return types.SimpleNamespace(author=types.SimpleNamespace(id=uid, bot=False, mention=f"<@{uid}>"),
                                     channel=salon if salon_id == 77 else Salon(salon_id), content=texte)
    avant = database.get_packs(30)
    await cog.on_message(msg("aucune idée"))
    await cog.on_message(msg(joueur["nom"], salon_id=5))
    verifie("mauvaise réponse et mauvais salon ignorés", cog.partie and database.get_packs(30) == avant)
    pid = cog.partie["id"]
    await cog.on_message(msg(joueur["nom"]))
    verifie("bonne réponse : un pack, partie close",
            database.get_packs(30) == avant + 1 and cog.partie is None and "Trouvé" in salon.envois[-1].title)
    verifie("un second gagnant est impossible", not database.quiz_gagner(pid, 31, 1))
    n = len(salon.envois)
    await cog._tick(t + timedelta(minutes=30))
    verifie("pas de second quiz le même jour", len(salon.envois) == n)
    t += timedelta(days=1)
    await cog._tick(t)
    total = len(quiz.indices(joueurs[cog.partie["joueur_id"]]))
    for i in range(1, total + 1):
        await cog._tick(t + timedelta(minutes=10 * i))
    verifie("personne ne trouve : réponse révélée", cog.partie is None and "Personne" in salon.envois[-1].title)
    await cog._tick(Q.PARIS.localize(datetime(2027, 1, 7, 23, 0)).astimezone(timezone.utc))
    verifie("bot rallumé à 23 h : on saute le jour", cog.partie is None)


asyncio.run(deroule())

print("\n[6] /recherche")
trade = T.TradeCog(bot)
s2 = [c for c in cartes if c.get("saison") == 2]
s1 = next(c for c in cartes if c.get("saison", 1) == 1)
cible, troc = s2[0], s2[1]
for uid, card, n in ((40, troc, 2), (41, cible, 2), (41, troc, 1), (42, cible, 2), (43, cible, 1), (40, cible, 3)):
    for _ in range(n):
        database.check_user(uid)
        database.add_card_to_collection(uid, card["id"])
res = trade.detenteurs(cible, 40)
verifie("doubles seulement, sans moi, le plus facile à convaincre d'abord",
        [(u, n) for u, n, _ in res] == [(42, 2), (41, 2)], res)
verifie("ce qui lui manque et que j'ai en double", res[0][2] == [str(troc["id"])] and res[1][2] == [])
verifie("recherche sans accents ni casse", trade.chercher_cartes(T._sans_accents(cible["nom"]).upper()) == [cible])
verifie("une carte d'archive n'est pas proposée", s1 not in trade.chercher_cartes(s1["nom"]))

print("\n" + ("TOUS LES TESTS PASSENT" if not ECHECS else f"{len(ECHECS)} ECHEC(S) : {ECHECS}"))
sys.exit(bool(ECHECS))
