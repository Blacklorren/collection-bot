# -*- coding: utf-8 -*-
"""Tests hors-ligne des corrections de l'audit points & matchs (5 décembre 2026).

  - pronostics : résultat corrigé (reprise des points), annulation par réaction
    retirée, matchs du jour pas encore « passés » ;
  - /pack atomique ;
  - duels : seuil de puissance des packs, Elo du défenseur (gagne, ne perd jamais),
    duel + Elo dans la même transaction, classement borné à la saison,
    cartes cédées retirées de la compo au lancement.

discord.py n'est pas installé en dev : comme les autres tests, on extrait du
source (ast) les fonctions du cog et on les exécute telles quelles.

    py -3 tools/test_audit_points.py
"""
import ast
import io
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import database
TMPDIR = tempfile.mkdtemp(prefix="audit_points_")
database.DATA_DIR = TMPDIR
database.DB_NAME = os.path.join(TMPDIR, "test.db")
database.initialize_database()

import duel_engine as E

ECHECS = []


def verifie(nom, cond, detail=""):
    print(("  ok   " if cond else "  ECHEC ") + nom + (("  | " + str(detail)) if detail else ""))
    if not cond:
        ECHECS.append(nom)


def points(uid):
    return database.get_user_data(uid)["points"]


def sql(query, params=()):
    with database._connect() as con:
        return con.execute(query, params).fetchall()


# --------------------------------------------------------------------------
print("\n[1] Pronostics : un résultat corrigé reprend ce qui a été payé à tort")
# --------------------------------------------------------------------------
passe = datetime.now(timezone.utc) - timedelta(days=1)
database.create_match(None, "evt-1", None, "Nantes", "Paris", passe)
mid = sql("SELECT id FROM matchs WHERE event_id = 'evt-1'")[0][0]
U1, U2, U3 = 101, 102, 103
for uid, prono in ((U1, "1"), (U2, "2"), (U3, "N")):
    database.save_or_update_pronostic(uid, mid, prono)
base = {uid: points(uid) for uid in (U1, U2, U3)}

b = database.settle_match_result(mid, "1", "25-23", 50)
verifie("1er règlement : un crédité, personne débité", b == {"credites": 1, "debites": 0}, b)
verifie("le bon prono est payé", points(U1) == base[U1] + 50)

b = database.settle_match_result(mid, "1", "25-23", 50)
verifie("rejouer le même résultat ne paie pas deux fois",
        b == {"credites": 0, "debites": 0} and points(U1) == base[U1] + 50, b)

b = database.settle_match_result(mid, "2", "23-25", 50)
verifie("correction : l'ancien gagnant est débité, le nouveau crédité",
        b == {"credites": 1, "debites": 1}, b)
verifie("solde de l'ancien gagnant revenu au départ", points(U1) == base[U1])
verifie("solde du nouveau gagnant crédité", points(U2) == base[U2] + 50)
verifie("le nul n'a jamais rien touché", points(U3) == base[U3])
lb = {r["user_id"]: r["total_points"] for r in
      database.get_general_leaderboard(50, limit=None, depuis=None)}
verifie("soldes et classement disent la même chose", lb == {U2: 50}, lb)
verifie("match inconnu -> None", database.settle_match_result(999999, "1", "1-0") is None)

verifie("résultat lu dans le score",
        [database.resultat_from_score(s) for s in ("25-23", "23-25", "24-24", "abc", "1-2-3")]
        == ["1", "2", "N", None, None])

# --------------------------------------------------------------------------
print("\n[2] Pronostics : retirer sa réaction annule, sans effacer un nouveau choix")
# --------------------------------------------------------------------------
futur = datetime.now(timezone.utc) + timedelta(days=2)
database.create_match(None, "evt-2", None, "Montpellier", "Chambéry", futur)
mid2 = sql("SELECT id FROM matchs WHERE event_id = 'evt-2'")[0][0]
database.save_or_update_pronostic(U1, mid2, "2")
verifie("retirer une AUTRE réaction (changement d'avis) ne touche pas au prono",
        not database.delete_pronostic(U1, mid2, "1")
        and database.get_user_pronostic(U1, mid2)["pronostic"] == "2")
verifie("retirer SA réaction annule le prono",
        database.delete_pronostic(U1, mid2, "2") and database.get_user_pronostic(U1, mid2) is None)
verifie("un prono déjà payé n'est jamais effacé", not database.delete_pronostic(U2, mid, "2"))

# --------------------------------------------------------------------------
print("\n[3] Résultats : un match de ce soir n'est pas « passé » ce matin")
# --------------------------------------------------------------------------
dans_une_heure = datetime.now(timezone.utc) + timedelta(hours=1)
database.create_match(None, "evt-3", None, "Ivry", "Dunkerque", dans_une_heure)
a_verifier = {m["event_id"] for m in
              database.get_matches_to_check_results(datetime.now(timezone.utc) - timedelta(days=10))}
verifie("match pas commencé exclu", "evt-3" not in a_verifier, a_verifier)
verifie("match futur exclu", "evt-2" not in a_verifier, a_verifier)
sql("UPDATE matchs SET resultat = NULL WHERE event_id = 'evt-1'")
a_verifier = {m["event_id"] for m in
              database.get_matches_to_check_results(datetime.now(timezone.utc) - timedelta(days=10))}
verifie("match d'hier sans résultat inclus", "evt-1" in a_verifier, a_verifier)

# --------------------------------------------------------------------------
print("\n[4] /pack : achat atomique et conditionné au solde")
# --------------------------------------------------------------------------
P = 201
database.check_user(P)
sql("UPDATE users SET points = 400, packs = 0 WHERE user_id = ?", (P,))
verifie("achat de 2 packs à 150", database.buy_packs(P, 2, 150))
d = database.get_user_data(P)
verifie("points débités et packs crédités ensemble", (d["points"], d["packs"]) == (100, 2),
        (d["points"], d["packs"]))
verifie("achat refusé si le solde ne suffit plus", not database.buy_packs(P, 1, 150))
d = database.get_user_data(P)
verifie("rien n'a bougé après un refus", (d["points"], d["packs"]) == (100, 2))

# --------------------------------------------------------------------------
print("\n[5] Moteur : seuil de puissance et Elo du défenseur")
# --------------------------------------------------------------------------
verifie("seuil affiché pour 100 de puissance = 75", E.pack_power_floor(100) == 75)
verifie("défense à 75 compte", E.counts_for_packs(100, 75))
verifie("défense à 74 ne compte pas", not E.counts_for_packs(100, 74))
verifie("défense affichée 75 (74,6) compte : on juge ce qui est affiché",
        E.counts_for_packs(100.2, 74.6))
verifie("défense plus forte compte", E.counts_for_packs(60, 120))

att, dfd = E.elo_apply_duel(1000, 1000, 1.0)
verifie("victoire de l'attaquant : +16, défenseur inchangé", (att, dfd) == (1016, 1000), (att, dfd))
att, dfd = E.elo_apply_duel(1000, 1000, 0.0)
verifie("défense tenue : le défenseur récupère exactement la mise", (att, dfd) == (984, 1016),
        (att, dfd))
att, dfd = E.elo_apply_duel(1200, 1000, 0.0, k=8)
verifie("transfert à somme nulle, même hors bande", (1200 - att) == (dfd - 1000) > 0, (att, dfd))
for ea, ed, r in ((900, 1300, 0.0), (1300, 900, 1.0), (1000, 1000, 0.5)):
    _, nd = E.elo_apply_duel(ea, ed, r)
    verifie("le défenseur ne perd jamais (%d vs %d, %s)" % (ea, ed, r), nd >= ed, nd)

# --------------------------------------------------------------------------
print("\n[6] Base : duel + Elo dans la même transaction, packs sous le seuil exclus")
# --------------------------------------------------------------------------
A, F1, F2, F3 = 301, 302, 303, 304
for uid in (A, F1, F2, F3):
    database.check_user(uid)
    database.set_user_elo(uid, 1000)
lu = {s: None for s in E.SLOTS}
database.record_duel(A, F1, 30, 20, A, True, 1000, 1000, 1016, 1000, lu, lu,
                     compte_pack=True, apply_elo=True)
database.record_duel(A, F2, 30, 20, A, True, 1016, 1000, 1031, 1000, lu, lu,
                     compte_pack=False, apply_elo=True)
database.record_duel(A, F3, 20, 30, F3, True, 1031, 1000, 1014, 1017, lu, lu,
                     compte_pack=True, apply_elo=True)
verifie("Elo attaquant appliqué en delta", database.get_user_elo(A) == 1014, database.get_user_elo(A))
verifie("Elo du défenseur qui a tenu appliqué", database.get_user_elo(F3) == 1017)
verifie("défenseur battu inchangé", database.get_user_elo(F1) == 1000)
depuis = "2000-01-01 00:00:00"
verifie("la victoire sous le seuil ne compte pas pour les packs",
        database.count_beaten_opponents_for(A, depuis) == 1,
        database.count_beaten_opponents_for(A, depuis))
verifie("…ni comme « déjà battu »",
        database.count_ranked_attacks_between(A, F2, depuis, wins_only=True) == 0)
verifie("…mais elle reste un match joué (plafond quotidien)",
        database.count_ranked_attacks_for(A, depuis) == 3)

# Un défenseur gagne des points pendant que l'attaquant joue : le delta ne les écrase pas.
database.set_user_elo(F1, 1050)
database.record_duel(F1, F2, 20, 30, F2, True, 1000, 1000, 984, 1016, lu, lu, apply_elo=True)
verifie("delta : les points gagnés ailleurs entre-temps sont conservés",
        database.get_user_elo(F1) == 1034, database.get_user_elo(F1))

# --------------------------------------------------------------------------
print("\n[7] Classement Elo : la saison en cours seulement, défenseurs qui ont tenu inclus")
# --------------------------------------------------------------------------
ANCIEN, PASSIF = 401, 402
database.check_user(ANCIEN)
database.check_user(PASSIF)
vieux = database.record_duel(ANCIEN, A, 30, 20, ANCIEN, True, 1000, 1000, 1016, 1000, lu, lu)
sql("UPDATE duels SET created_at = '2026-08-01 10:00:00' WHERE id = ?", (vieux,))
database.record_duel(A, PASSIF, 30, 20, A, True, 1014, 1000, 1020, 1000, lu, lu)
lb = {r["user_id"]: r for r in database.get_duel_leaderboard(limit=50, depuis="2026-09-04 00:00:00")}
verifie("un joueur qui n'a attaqué qu'avant la saison n'apparaît pas", ANCIEN not in lb)
verifie("un défenseur qui n'a fait que perdre n'apparaît pas", PASSIF not in lb and F1 in lb)
verifie("un défenseur qui a tenu apparaît", F3 in lb)
verifie("le bilan ignore les duels d'avant la saison",
        lb[A]["defenses"] == 0 and lb[A]["matchs"] == 4, dict(lb[A]))
tout = {r["user_id"] for r in database.get_duel_leaderboard(limit=50, depuis=None)}
verifie("depuis=None rend tout l'historique", ANCIEN in tout)

# --------------------------------------------------------------------------
print("\n[8] Cog : cartes cédées pendant la préparation retirées au lancement")
# --------------------------------------------------------------------------
path = os.path.join(ROOT, "cogs", "duel_cog.py")
with io.open(path, encoding="utf-8") as f:
    tree = ast.parse(f.read(), filename=path)
ns = {"database": database, "E": E}
for node in ast.walk(tree):
    if isinstance(node, ast.FunctionDef) and node.name in (
            "purge_unowned", "unowned_message", "_defender_elo_text"):
        node.decorator_list = []
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])),
                     "<duel_cog:%s>" % node.name, "exec"), ns)


class FakeCog(object):
    def auto_lineup(self, uid):
        return {"recalculee": True}


class FakeSession(object):
    pass


J = 501
database.add_card_to_collection(J, 1)
s = FakeSession()
s.attacker = type("M", (), {"id": J})()
s.lineup_a = {s_: None for s_ in E.SLOTS}
s.lineup_a["GB"] = {"id": 1, "nom": "Gardé"}
s.lineup_a["PIV"] = {"id": 2, "nom": "Cédé"}
s.lineup_best = None
partis = ns["purge_unowned"](FakeCog(), s)
verifie("la carte cédée est retirée, l'autre reste",
        partis == ["Cédé"] and s.lineup_a["PIV"] is None and s.lineup_a["GB"]["id"] == 1, partis)
verifie("la compo optimale de référence est recalculée", s.lineup_best == {"recalculee": True})
verifie("rien à retirer -> liste vide", ns["purge_unowned"](FakeCog(), s) == [])
msg = ns["unowned_message"](["A", "B"])
verifie("message au pluriel", "ne sont plus" in msg and "retirées" in msg, msg)
verifie("message au singulier", "n'est plus" in ns["unowned_message"](["A"]))
verifie("ligne Elo défenseur : gain affiché", "→ **1016**" in ns["_defender_elo_text"](1000, 1016))
verifie("ligne Elo défenseur : vieux duel sans Elo toléré",
        "inchangé" in ns["_defender_elo_text"](None, None))

print()
if ECHECS:
    print("%d ECHEC(S) : %s" % (len(ECHECS), ", ".join(ECHECS)))
    sys.exit(1)
print("TOUS LES TESTS AUDIT PASSENT")
