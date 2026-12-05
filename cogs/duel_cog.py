"""
Duels entre joueurs (Saison 2) — ASYMÉTRIQUES.

PRINCIPE : un duel n'exige plus que les deux joueurs soient connectés en même
temps. On attaque qui on veut, dès lors que les DEUX camps peuvent aligner une
ÉQUIPE COMPLÈTE (7 cartes distinctes de la saison), et le match se résout
immédiatement. Une collection qui débute est donc intouchable : un poste vide
vaut une Commune sans club ni bonus, sa défense n'était pas un match mais un
cadeau. Seul l'entraînement contre le bot reste ouvert à toute collection.

  - L'ATTAQUANT est présent : il compose son équipe, puis lance l'attaque.
  - Le DÉFENSEUR est absent : son équipe est sa COMPO AUTOMATIQUE, c'est-à-dire
    ses meilleures cartes de la saison en cours (`auto_lineup`). Elle se met donc
    à jour toute seule quand sa collection grandit, et elle est impossible à
    saboter — personne ne peut laisser une défense fantoche pour offrir des
    victoires à ses amis.
  - Le défenseur NE PERD JAMAIS : ni Elo, ni pack. Quand sa défense tient, il
    récupère les points d'Elo que l'attaquant vient de perdre (5 déc. 2026) — un
    transfert, pas une création. Sa défense ne lui rapporte en revanche aucun
    pack. Il reçoit un compte-rendu en MP. Se faire attaquer pendant son sommeil
    n'est donc jamais une punition, et jamais un revenu en packs.

RÉCOMPENSES : un match ne rapporte QUE de l'Elo. Les packs tombent une fois par
jour, par paliers (cf duel_engine.DAILY_PACK_LADDER et la boucle
daily_packs_loop), et le barème compte des **adversaires DISTINCTS battus en
attaque** — rebattre la même cible dans la journée ne compte qu'une fois. C'est
l'anti-farm : les 2 packs exigent cinq adversaires différents, hors de portée en
matraquant les deux ou trois collections les plus faibles du serveur. Corollaire :
la 2ᵉ attaque autorisée sur une même cible est un droit à la REVANCHE, utile
seulement si on a perdu la première — et comme le palier haut est à 5 sur 6
matchs, la journée garde exactement un match de marge pour cette revanche.
Seuil de puissance (5 déc. 2026) : une victoire ne compte que si la défense battue
pesait au moins 75 % de l'équipe alignée (duel_engine.PACK_MIN_POWER_RATIO).

ÉTAT (handoff) :
  ✅ Moteur d'équilibrage   -> duel_engine.py (testé Monte-Carlo)
  ✅ Fonctions DB           -> database.py (elo, record_duel, anti-farm, leaderboard)
  ✅ Flux ASYNCHRONE        -> /defi @membre [amical] : composition -> match -> Elo
  ✅ Compo du défenseur     -> auto_lineup() sur sa collection, figée au lancement de l'attaque
  ✅ Composition MANUELLE   -> DuelPrepView / LineupPicker : l'attaquant ajuste son équipe
     slot par slot dans un menu privé (éphémère), avec un bouton « Compo automatique ».
  ✅ Elo asymétrique        -> elo_apply_duel() : l'attaquant joue son Elo, le défenseur
     ne perd jamais et récupère la mise de l'attaquant quand sa défense tient
  ✅ Compte-rendu défenseur -> MP après chaque attaque subie (plafonné)
  ✅ Classement             -> /classement_duel
  ✅ Historique             -> /historique_duel [membre] · /defenses [membre]
  ✅ Bande Elo DOUCE        -> classé hors bande autorisé, mais K réduit
  ✅ Packs quotidiens        -> daily_packs_loop : bilan de la veille -> packs (idempotent)
  ✅ Compo préremplie       -> dernière compo jouée (cartes encore possédées), sinon compo auto
  ✅ Narration              -> coup d'envoi → mi-temps → résultat (éditions successives)
  ✅ Préparation PRIVÉE     -> le message de /defi est éphémère : le salon ne voit que le résultat
  ✅ Résultat COMPACT       -> deux lignes dans le FIL du jour + bouton « Feuille de match »
  ✅ Entraînement solo      -> /defi en visant le BOT (testeurs uniquement) : équipe synthétique
     tirée de cards.json (paramètre `difficulte`), et RIEN n'est écrit en base.

Gating : beta_guard (visible-mais-bloqué jusqu'au 25 août, cf beta.py).
"""
import asyncio
import json
import os
import random
import re
from datetime import date, datetime, timedelta

import discord
import pytz
from discord import app_commands
from discord.ext import commands, tasks

import database
import duel_engine as E
from beta import beta_guard, BetaLocked, is_tester
from cogs.collection_cog import load_cards_data, RARITY_EMOJI, saison_de, saison_en_cours

PARIS = pytz.timezone("Europe/Paris")

# --- Réglages anti-farm (surchargeables via .env) ---
DUEL_ELO_BAND = int(os.getenv("DUEL_ELO_BAND", str(E.ELO_BAND)))   # au-delà : classé « hors bande »
DUEL_SOFT_K = int(os.getenv("DUEL_SOFT_K", str(E.ELO_K_SOFT)))     # K réduit hors bande

# Plafond DUR : passé DAILY_MATCH_CAP attaques classées, la journée est terminée.
# Ce n'est plus un plafond de récompenses (les gains par match n'existent plus),
# c'est la LONGUEUR de la journée de jeu — et donc ce qui borne les paliers de packs.
DAILY_MATCH_CAP = int(os.getenv("DUEL_DAILY_MATCH_CAP", "6"))      # attaques classées/jour/joueur
# Deux attaques par cible et par jour. Depuis que le barème compte des adversaires
# DISTINCTS, ce plafond n'est plus l'anti-farm principal : il sert surtout de droit
# à la revanche (la 2ᵉ attaque ne rapporte un pack que si la 1ʳᵉ a été perdue) et
# de garde-fou contre le harcèlement d'une seule cible.
DAILY_PAIR_CAP = int(os.getenv("DUEL_DAILY_PAIR_CAP", "2"))        # duels classés/jour entre 2 mêmes joueurs

# La défense ne rapporte plus rien — elle protège l'Elo, elle ne le fait pas monter.
# Ce plafond ne limite donc PAS les attaques subies (on ne peut pas empêcher les
# autres de nous défier), seulement les MP de compte-rendu qu'elles déclenchent.
DEFENSE_DM_CAP = int(os.getenv("DUEL_DEFENSE_DM_CAP", "5"))           # MP de compte-rendu/jour

# --- Publication des résultats ---
# Un duel = un message. À plusieurs dizaines de matchs par jour, le salon devient
# illisible. Deux réponses cumulées : le résultat public tient en DEUX LIGNES (le
# détail complet se demande au bouton, en éphémère), et il atterrit dans un FIL
# quotidien — un fil n'occupe qu'UNE ligne dans le salon quel que soit le nombre de
# messages qu'il contient, et s'archive tout seul le lendemain.


def _env_channel_id(nom):
    """Un identifiant de salon lu dans l'environnement, ou None.

    Volontairement TOLÉRANT. Cette valeur se saisit à la main dans un panneau
    d'hébergeur, où une variable déclarée mais vide, un espace collé au bout ou une
    coquille sont la norme. Or le cog est chargé dans `setup_hook` sans filet : une
    ValueError ici empêcherait le bot ENTIER de démarrer — pour un simple réglage de
    rangement. On préfère perdre le salon dédié et le dire dans les logs.
    """
    brut = (os.getenv(nom) or "").strip().strip('"\'')
    if not brut:
        return None
    try:
        return int(brut)
    except ValueError:
        print(f"⚠️ (DUELS) {nom}={brut!r} n'est pas un identifiant de salon : ignoré, "
              f"les résultats resteront dans le salon du /defi.")
        return None


DUEL_CHANNEL_ID = _env_channel_id("DUEL_CHANNEL_ID")               # vide : le salon du /defi
# Même tolérance que ci-dessus : « false » ou « non » saisis dans un panneau
# d'hébergeur doivent désactiver les fils, pas être lus comme un « oui » muet.
DUEL_USE_THREAD = ((os.getenv("DUEL_USE_THREAD") or "1").strip().lower()
                   not in ("0", "false", "non", "no", "off"))

# custom_id FIXE du bouton « Feuille de match » : c'est ce qui en fait une vue
# persistante, donc encore cliquable des semaines plus tard, après un redémarrage.
SHEET_CUSTOM_ID = "duel:sheet"

# --- Distribution quotidienne des packs ---
# Boucle de POLLING plutôt qu'un rendez-vous fixe à minuit : un bot redémarré à
# 00 h 02 raterait le rendez-vous, et personne ne serait payé ce jour-là. Ici on
# repasse régulièrement et on solde les journées en retard — le bot peut tomber
# une nuit entière, la journée sera payée à son réveil.
DAILY_PACKS_CHECK_MINUTES = int(os.getenv("DUEL_DAILY_PACKS_CHECK_MINUTES", "15"))
DAILY_PACKS_CATCHUP_DAYS = int(os.getenv("DUEL_DAILY_PACKS_CATCHUP_DAYS", "7"))

# --- Entraînement solo : /defi en visant le bot (testeurs uniquement, cf beta.is_tester).
# Le bot n'est pas un joueur : son équipe est synthétique et RIEN n'est écrit en base.
SPAR_RARITIES = ["Commun", "Peu Commun", "Rare", "Épique", "Légendaire"]
SPAR_DEFAULT_RARITY = "Rare"

# Verrou : un joueur ne peut préparer qu'une attaque à la fois.
# Seuls les ATTAQUANTS y figurent — un défenseur absent n'a rien à verrouiller,
# et plusieurs joueurs peuvent parfaitement attaquer la même cible en parallèle.
ACTIVE_DUELISTS = set()


def _midnight_utc(jour: date) -> str:
    """Minuit (Europe/Paris) d'un jour donné, au format comparable par SQLite (UTC)."""
    minuit = PARIS.localize(datetime(jour.year, jour.month, jour.day))
    return minuit.astimezone(pytz.utc).strftime("%Y-%m-%d %H:%M:%S")


def _today_start_iso():
    """Minuit (Europe/Paris) du jour courant, au format comparable par SQLite (UTC)."""
    return _midnight_utc(datetime.now(PARIS).date())


def _day_bounds(jour: date):
    """(début inclus, fin exclue) d'une journée de Paris, en UTC.

    La borne haute est calculée à partir de la DATE du lendemain, jamais par
    `début + 24 h` : les deux nuits de changement d'heure durent 23 h et 25 h, et
    un décalage d'une heure ferait basculer les duels de fin de soirée dans la
    mauvaise journée — donc dans le mauvais décompte de victoires.
    """
    return _midnight_utc(jour), _midnight_utc(jour + timedelta(days=1))


def _fmt_date(created_at):
    """created_at SQLite (UTC) -> 'jj/mm' heure de Paris."""
    try:
        dt = datetime.strptime(str(created_at), "%Y-%m-%d %H:%M:%S")
        return pytz.utc.localize(dt).astimezone(PARIS).strftime("%d/%m")
    except (ValueError, TypeError):
        return "?"


_JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_MOIS = ("janvier", "février", "mars", "avril", "mai", "juin",
         "juillet", "août", "septembre", "octobre", "novembre", "décembre")
# Le n° de match est relu dans le pied de l'embed public (cf MatchSheetView).
_MATCH_RE = re.compile(r"Match #(\d+)")


def _thread_name_for(now=None):
    """Le nom du fil du jour : « ⚔️ Duels — vendredi 5 septembre ».

    Les noms de jours et de mois sont écrits à la main : la locale de la machine
    n'est pas forcément française, et strftime("%A") rendrait « Friday » sur un
    serveur anglais. C'est aussi ce nom qui sert de CLÉ pour retrouver le fil du
    jour — il doit donc rester strictement stable d'un appel à l'autre."""
    now = now or datetime.now(PARIS)
    return f"⚔️ Duels — {_JOURS[now.weekday()]} {now.day} {_MOIS[now.month - 1]}"


class DuelSession:
    """État d'un duel asymétrique pendant la phase de préparation.

    Seul l'attaquant est présent : l'équipe du défenseur est déjà figée au moment
    du `/defi`, pour que la puissance annoncée à l'attaquant soit exactement celle
    qu'il affrontera, même s'il met dix minutes à composer.
    """

    def __init__(self, attacker, defender, ranked, lineup_a, lineup_d, sparring=False,
                 lineup_best=None):
        self.attacker = attacker          # discord.Member (présent)
        self.defender = defender          # discord.Member (absent, ou le bot en entraînement)
        self.ranked = ranked
        self.sparring = sparring          # adversaire = le bot : aucune lecture/écriture en base
        self.lineup_a = lineup_a if lineup_a is not None else {s: None for s in E.SLOTS}
        self.lineup_d = lineup_d if lineup_d is not None else {s: None for s in E.SLOTS}
        # La MEILLEURE équipe possible, figée à l'ouverture comme celle du défenseur.
        # Elle sert de repère : la compo préremplie est la dernière compo jouée, qui
        # peut avoir vieilli de plusieurs packs sans que le joueur s'en aperçoive.
        self.lineup_best = lineup_best
        self.cancelled = False            # annulation/expiration : invalide le picker ouvert

    def defender_power(self):
        return E.team_power(self.lineup_d)[0]

    def best_power(self):
        """Puissance de l'équipe optimale, ou None si on ne l'a pas calculée."""
        return E.team_power(self.lineup_best)[0] if self.lineup_best else None

    def best_gain(self):
        """Ce que le joueur laisse sur la table, en points entiers, ou 0.

        Comparaison sur les valeurs ARRONDIES : c'est ce que le joueur lit à
        l'écran, et annoncer « +1 » quand les deux compos affichent le même
        nombre passerait pour un bug."""
        best = self.best_power()
        if best is None:
            return 0
        return max(0, round(best) - round(E.team_power(self.lineup_a)[0]))


class LineupPicker(discord.ui.View):
    """Sélecteur privé (éphémère) : un poste, puis le joueur qui l'occupe.

    Il n'y a PLUS d'étape « club ». Elle demandait au joueur de deviner dans quel
    club se trouvait son meilleur gardien : le club est un critère de rangement,
    pas de décision. On pense « mon meilleur gardien », jamais « un Nantais ».

    À la place, la liste des joueurs est celle du poste courant, triée par ce que
    chaque carte RAPPORTE réellement à l'équipe — synergie comprise. Le meilleur
    choix est donc toujours en première ligne, et deux Rares à leur poste cessent
    d'être indiscernables. Composer coûte deux interactions par poste au lieu de
    trois, et surtout plus rien à deviner.

    Une même carte ne peut occuper qu'un seul slot : elle est déplacée, et le
    montant affiché tient déjà compte du poste qu'elle laisse vide en partant.
    """

    def __init__(self, cog, session, main_view):
        super().__init__(timeout=180)
        self.cog = cog
        self.s = session
        self.main_view = main_view
        self.user_id = session.attacker.id
        self.current_slot = E.SLOTS[0]
        self._cards = None            # collection jouable, lue une fois
        self._refresh_components()

    async def interaction_check(self, interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Ce n'est pas ton équipe.", ephemeral=True)
            return False
        if self.s.cancelled:
            await interaction.response.send_message("⌛ Cette attaque a été annulée ou a expiré.", ephemeral=True)
            self.stop()
            return False
        # Composer, c'est travailler sur l'attaque : sans ça, le message de
        # préparation (300 s) expirait pendant qu'on était dans le picker, dont les
        # clics ne réarment que son propre délai.
        self.main_view.keep_alive()
        return True

    def lineup(self):
        return self.s.lineup_a

    def _owned_cards(self):
        """Les cartes jouables possédées, dédupliquées, lues UNE fois.

        Le picker se rafraîchit à chaque clic : relire la base à chaque interaction
        ne servirait qu'à payer sept requêtes pour composer une équipe. La
        collection PEUT bouger pendant la préparation (un `/echange` en parallèle) :
        c'est revérifié au lancement (`DuelCog.purge_unowned`), qui vide ce cache."""
        if self._cards is None:
            seen, cards = set(), []
            for cid in database.get_user_collection(self.user_id):
                if cid in seen:
                    continue
                seen.add(cid)
                card = self.cog.get_card(cid)
                if self.cog.jouable(card):
                    cards.append(card)
            self._cards = cards
        return self._cards

    def _placed_slots(self):
        """{card_id: slot} des cartes déjà alignées."""
        return {c["id"]: slot for slot, c in self.lineup().items() if c}

    def _with_card(self, card, slot):
        """La compo telle qu'elle serait si `card` occupait `slot`.

        La carte est retirée du poste qu'elle occupait éventuellement : c'est un
        DÉPLACEMENT, pas une copie, et le poste laissé vide compte dans le total."""
        essai = dict(self.lineup())
        for s, c in essai.items():
            if c and c["id"] == card["id"]:
                essai[s] = None
        essai[slot] = card
        return essai

    def _candidates(self, slot):
        """[(carte, gain), …] pour `slot`, du meilleur choix au pire.

        Le gain est la vraie différence de puissance d'équipe, synergie comprise :
        c'est le seul chiffre qui permette de choisir sans essayer chaque carte
        l'une après l'autre. Trier dessus met le meilleur choix en première ligne.

        Discord plafonne un menu à 25 entrées. La coupe se fait donc APRÈS le tri,
        sur les choix les moins utiles — et la carte déjà en place est gardée quoi
        qu'il arrive, sinon elle disparaîtrait de son propre poste."""
        actuel = E.team_power(self.lineup())[0]
        notes = [(c, E.team_power(self._with_card(c, slot))[0] - actuel)
                 for c in self._owned_cards()]
        notes.sort(key=lambda t: (-t[1], str(t[0].get("nom", ""))))
        en_place = self.lineup().get(slot)
        garde = notes[:25]
        if en_place and not any(c["id"] == en_place["id"] for c, _ in garde):
            garde = garde[:24] + [(en_place, 0.0)]
        return garde

    def _refresh_components(self):
        placed = self._placed_slots()
        en_place = self.lineup().get(self.current_slot)

        # 1) Le poste sur lequel on travaille. La description montre qui l'occupe,
        #    pour qu'on repère d'un coup d'œil le trou à combler.
        self.slot_select.options = [
            discord.SelectOption(
                label=f"{slot} · {E.SLOT_LABELS[slot]}"[:100], value=slot,
                description=((self.lineup()[slot]["nom"] if self.lineup().get(slot)
                              else "(vide)")[:100]),
                default=(slot == self.current_slot))
            for slot in E.SLOTS]

        # 2) Qui joue à ce poste. Trié par gain, description chiffrée : le joueur
        #    n'a plus à essayer les cartes une par une pour comparer.
        card_opts = []
        for card, gain in self._candidates(self.current_slot):
            fit = ("à son poste" if E.normalize_poste(card.get("poste")) == self.current_slot
                   else "hors poste")
            if en_place and card["id"] == en_place["id"]:
                bout = "en place"
            elif abs(round(gain)) < 1:
                bout = "sans changement"
            else:
                # Même signe moins que les pourcentages de la feuille de match
                # (U+2212) : un trait d'union se lit comme une puce d'énumération
                # au milieu des séparateurs « · ».
                bout = f"+{round(gain)}" if gain > 0 else f"−{abs(round(gain))}"
            venu = placed.get(card["id"])
            if venu and venu != self.current_slot:
                bout += f" · quitte {venu}"
            card_opts.append(discord.SelectOption(
                label=card["nom"][:100], value=str(card["id"]),
                description=f"{card['rarete']} · {fit} · {bout}"[:100],
                emoji=RARITY_EMOJI.get(card["rarete"], "🔹"),
                default=bool(en_place and card["id"] == en_place["id"])))
        self.card_select.options = card_opts or [
            discord.SelectOption(label="(aucune carte jouable)", value="__none__")]
        self.card_select.disabled = not card_opts
        self.card_select.placeholder = f"2️⃣ Qui joue {E.SLOT_LABELS[self.current_slot].lower()} ?"

    def _embed(self):
        lu = self.lineup()
        lines = []
        for slot in E.SLOTS:
            card = lu.get(slot)
            marker = "▸ " if slot == self.current_slot else "  "
            if card:
                emoji = RARITY_EMOJI.get(card["rarete"], "🔹")
                fit = "✓" if E.normalize_poste(card.get("poste")) == slot else "✗"
                lines.append(f"{marker}`{slot}` {emoji} {card['nom']} {fit}")
            else:
                lines.append(f"{marker}`{slot}` — *(vide)*")
        pow_, _ = E.team_power(lu)
        filled = sum(1 for c in lu.values() if c)
        e = discord.Embed(title="🛠️ Compose ton équipe", description="\n".join(lines), color=discord.Color.gold())
        e.add_field(name="🛡️ Défense adverse",
                    value=f"puissance **{round(self.s.defender_power())}**", inline=False)
        # Le picker ne peut plus rendre l'équipe plus forte que « Optimale » : il sert
        # à aligner qui on veut. Autant dire ce que ça coûte, plutôt que de laisser
        # croire qu'un réglage manuel pourrait faire mieux.
        manque = self.s.best_gain()
        if manque:
            e.add_field(name="✨ Compo optimale",
                        value=f"puissance **{round(self.s.best_power())}** (+{manque})",
                        inline=False)
        # Le bonus de poste en POURCENTAGE, comme sur la feuille de match : c'est le
        # même bonus, il doit se dire avec les mêmes mots des deux côtés de l'écran.
        e.set_footer(text=f"{filled}/7 postes · ta puissance {round(pow_)} · "
                          f"✓ = à son poste ({E.pct_text(E.POSTE_BONUS)}, "
                          f"seul à compter pour la synergie de club)")
        return e

    async def _apply(self, interaction):
        self._refresh_components()
        await interaction.response.edit_message(embed=self._embed(), view=self)
        await self.main_view.refresh()

    async def _goto(self, interaction, pas):
        """Poste suivant/précédent. Enchaîner les sept postes sans repasser par le
        menu, c'est ce qui fait tomber la composition complète de 21 interactions
        à 14 — et le picker expire au bout de 180 s."""
        i = (E.SLOTS.index(self.current_slot) + pas) % len(E.SLOTS)
        self.current_slot = E.SLOTS[i]
        self._refresh_components()
        await interaction.response.edit_message(embed=self._embed(), view=self)

    @discord.ui.select(placeholder="1️⃣ Sur quel poste ?", row=0)
    async def slot_select(self, interaction, select):
        self.current_slot = select.values[0]
        self._refresh_components()
        await interaction.response.edit_message(embed=self._embed(), view=self)

    @discord.ui.select(placeholder="2️⃣ Qui joue ici ?", row=1)
    async def card_select(self, interaction, select):
        val = select.values[0]
        if val == "__none__":
            return await interaction.response.defer()
        card = self.cog.get_card(val)
        if not card:
            return await interaction.response.send_message("Carte introuvable.", ephemeral=True)
        lu = self.lineup()
        # une carte = un seul slot : on la retire de son slot précédent éventuel
        for slot, c in lu.items():
            if c and c["id"] == card["id"]:
                lu[slot] = None
        lu[self.current_slot] = card
        await self._apply(interaction)

    @discord.ui.button(emoji="◀", style=discord.ButtonStyle.grey, row=2)
    async def prev_btn(self, interaction, button):
        await self._goto(interaction, -1)

    @discord.ui.button(emoji="▶", style=discord.ButtonStyle.grey, row=2)
    async def next_btn(self, interaction, button):
        await self._goto(interaction, +1)

    @discord.ui.button(label="Vider", emoji="🗑️", style=discord.ButtonStyle.grey, row=2)
    async def clear_btn(self, interaction, button):
        self.lineup()[self.current_slot] = None
        await self._apply(interaction)

    # « Optimale » et pas « automatique », sans dé : depuis que `best_lineup` rend
    # l'optimum exact, ce bouton ne tire plus rien au sort — il donne la meilleure
    # équipe possible. Un dé faisait fuir précisément ceux qui la cherchaient.
    @discord.ui.button(label="Optimale", emoji="✨", style=discord.ButtonStyle.blurple, row=2)
    async def auto_btn(self, interaction, button):
        auto = self.cog.auto_lineup(self.user_id)
        lu = self.lineup()
        lu.clear()
        lu.update(auto)
        await self._apply(interaction)

    @discord.ui.button(label="Lancer l'attaque", emoji="⚔️", style=discord.ButtonStyle.green, row=2)
    async def launch_btn(self, interaction, button):
        if not any(self.lineup().values()):
            return await interaction.response.send_message(
                "Aligne au moins une carte (ou clique « Compo automatique »).", ephemeral=True)
        partis = self.cog.purge_unowned(self.s)
        if partis:
            self._cards = None
            self._refresh_components()
            await interaction.response.edit_message(embed=self._embed(), view=self)
            await interaction.followup.send(self.cog.unowned_message(partis), ephemeral=True)
            await self.main_view.refresh()
            return
        e = self._embed()
        e.title = "⚔️ Équipe validée — le match se joue…"
        e.color = discord.Color.green()
        await interaction.response.edit_message(embed=e, view=None)
        self.stop()
        await self.main_view.launch()


class DuelPrepView(discord.ui.View):
    """Message ÉPHÉMÈRE de préparation : seul l'attaquant le voit.

    Il n'y a plus de phase d'acceptation ni d'attente : le défenseur est absent,
    son équipe est déjà connue, et le match part au clic. Personne d'autre n'a donc
    rien à faire de ces boutons — les laisser publics revenait à poster deux messages
    par duel dans un salon qui en encaisse des dizaines par jour. Le salon ne reçoit
    plus que le résultat, une fois le match joué.
    """

    def __init__(self, cog, session):
        super().__init__(timeout=300)
        self.cog = cog
        self.s = session
        self.message = None           # l'éphémère de l'attaquant : narration + feuille complète
        self.origin_channel = None    # salon d'où part le /defi : c'est là qu'ira le résultat
        self.launched = False
        self._sync_optimal_btn()

    def _sync_optimal_btn(self):
        """Le bouton « compo optimale » n'existe que s'il y a un écart à combler.

        Le proposer alors que l'optimale est déjà en place ferait douter de ce qui
        est aligné, et pousserait à cliquer pour rien avant chaque attaque."""
        present = self.optimal_btn in self.children
        utile = bool(self.s.best_gain())
        if utile and not present:
            self.add_item(self.optimal_btn)
        elif present and not utile:
            self.remove_item(self.optimal_btn)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.s.attacker.id:
            await interaction.response.send_message("Ce n'est pas ton attaque.", ephemeral=True)
            return False
        return True

    def build_embed(self):
        s = self.s
        pow_a = round(E.team_power(s.lineup_a)[0])
        pow_d = round(s.defender_power())
        if s.sparring:
            title = "🤖 Entraînement"
            desc = ("L'équipe du bot est prête.\n"
                    "Clique **Attaquer** pour valider ta compo préremplie, ou **Composer mon équipe** "
                    "pour l'ajuster dans un menu privé.")
            mode = "🤖 Entraînement — rien n'est enregistré"
            def_label = "🤖 Équipe du bot"
        else:
            title = f"⚔️ Attaque sur {s.defender.display_name}"
            desc = (f"{s.defender.display_name} n'a pas besoin d'être connecté : sa défense est "
                    f"son **équipe automatique**, ses meilleures cartes de la saison.\n\n"
                    "Ta compo est **préremplie** (dernière compo jouée, sinon compo auto). "
                    "Clique **Attaquer** pour la valider telle quelle, ou **Composer mon équipe** "
                    "pour l'ajuster dans un menu privé.")
            mode = f"Mode : {'🏆 Classé' if s.ranked else '🤝 Amical'} · seul ton Elo est en jeu"
            def_label = f"🛡️ Défense de {s.defender.display_name}"
        e = discord.Embed(title=title, description=desc, color=discord.Color.blurple())
        e.add_field(name=f"⚔️ {s.attacker.display_name}", value=f"puissance **{pow_a}**", inline=True)
        e.add_field(name=def_label, value=f"puissance **{pow_d}**", inline=True)
        # Le seuil de puissance se lit AVANT le match, recalculé à chaque changement
        # de compo : apprendre après coup qu'une victoire ne comptait pas, c'est la
        # découvrir une fois le match de la journée dépensé.
        if s.ranked and not s.sparring and any(s.lineup_a.values()):
            if E.counts_for_packs(E.team_power(s.lineup_a)[0], s.defender_power()):
                e.add_field(name="🎁 Packs", value="Une victoire ici **compte** pour tes packs du jour.",
                            inline=False)
            else:
                pct = round(E.PACK_MIN_POWER_RATIO * 100)
                e.add_field(
                    name="🎁 Packs",
                    value=f"⚠️ Cette défense pèse moins de **{pct} %** de ton équipe "
                          f"(il faudrait **{E.pack_power_floor(E.team_power(s.lineup_a)[0])}**) : "
                          f"une victoire ne rapportera **que de l'Elo**, pas de pack.",
                    inline=False)
        # La compo préremplie est la DERNIÈRE compo jouée : elle peut avoir vieilli de
        # plusieurs packs sans que le joueur s'en aperçoive. On ne la remplace pas
        # d'office — c'est peut-être son équipe fétiche — mais on chiffre le retard,
        # sinon il attaque avec une équipe périmée sans jamais le savoir.
        manque = s.best_gain()
        if manque:
            e.add_field(name="⚠️ Tu peux faire mieux",
                        value=f"Ta compo optimale vaudrait **{round(s.best_power())}** "
                              f"(+{manque}).", inline=False)
        e.set_footer(text=mode)
        return e

    def _cleanup(self):
        ACTIVE_DUELISTS.discard(self.s.attacker.id)

    def keep_alive(self):
        """Réarme le délai d'expiration. Dans discord.py 2.3, réassigner `timeout`
        sur une vue en cours repousse son échéance à maintenant + timeout."""
        if not self.launched and not self.s.cancelled:
            self.timeout = self.timeout

    async def refresh(self):
        self._sync_optimal_btn()
        if self.message:
            try:
                await self.message.edit(embed=self.build_embed(), view=self)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Utiliser la compo optimale", emoji="✨",
                       style=discord.ButtonStyle.blurple, row=1)
    async def optimal_btn(self, interaction, button):
        if self.launched or self.s.cancelled:
            return await interaction.response.defer()
        self.s.lineup_a = dict(self.s.lineup_best)
        self._sync_optimal_btn()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Composer mon équipe", emoji="🛠️", style=discord.ButtonStyle.blurple, row=0)
    async def compose_btn(self, interaction, button):
        picker = LineupPicker(self.cog, self.s, self)
        await interaction.response.send_message(embed=picker._embed(), view=picker, ephemeral=True)

    @discord.ui.button(label="Attaquer", emoji="⚔️", style=discord.ButtonStyle.green, row=0)
    async def attack_btn(self, interaction, button):
        """Valide la compo préremplie sans ouvrir le picker."""
        if not any(self.s.lineup_a.values()):
            return await interaction.response.send_message(
                "Tu n'as aucune carte alignée : clique « Composer mon équipe ».", ephemeral=True)
        # La compo a été figée au /defi : une carte cédée depuis par /echange ne
        # doit pas descendre sur le terrain.
        partis = self.cog.purge_unowned(self.s)
        if partis:
            self._sync_optimal_btn()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)
            return await interaction.followup.send(self.cog.unowned_message(partis), ephemeral=True)
        await interaction.response.defer()
        await self.launch()

    @discord.ui.button(label="Annuler", emoji="❌", style=discord.ButtonStyle.red, row=0)
    async def cancel_btn(self, interaction, button):
        if self.launched:
            return await interaction.response.defer()
        self.s.cancelled = True
        self._cleanup()
        e = self.build_embed()
        e.title = "❌ Attaque annulée"
        e.color = discord.Color.red()
        await interaction.response.edit_message(embed=e, view=None)
        self.stop()

    async def launch(self):
        """Lance le match. Idempotent : un double-clic ne joue pas deux duels."""
        if self.s.cancelled or self.launched:
            return
        self.launched = True
        self.s.cancelled = True   # invalide un picker resté ouvert
        await self.cog.play_match(self)

    async def on_timeout(self):
        if self.launched:
            return
        self.s.cancelled = True
        self._cleanup()
        if self.message:
            e = self.build_embed()
            e.title = "⌛ Attaque expirée (composition trop longue)"
            e.color = discord.Color.greyple()
            try:
                await self.message.edit(embed=e, view=None)
            except discord.HTTPException:
                pass


class MatchSheetView(discord.ui.View):
    """Le bouton « Feuille de match » collé sous chaque résultat public.

    Vue PERSISTANTE (timeout=None, custom_id fixe) : elle doit encore répondre des
    semaines plus tard, après n'importe quel redémarrage — sinon le fil du jour se
    remplit de boutons morts. discord.py 2.3 n'a pas `DynamicItem`, donc impossible
    d'encoder le n° de match dans le custom_id : on le relit dans le pied de l'embed
    cliqué (« Match #42 »), écrit par le bot et que personne d'autre ne peut altérer.
    """

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Feuille de match", emoji="📋",
                       style=discord.ButtonStyle.grey, custom_id=SHEET_CUSTOM_ID)
    async def sheet_btn(self, interaction, button):
        await self.cog.send_match_sheet(interaction)


# --- Classement ---
# Trente places, dix par page : d'un seul bloc, l'embed devenait un mur de texte
# dès quinze lignes. Découpé en pages, on double le nombre de joueurs affichés sans
# rien perdre en lisibilité.
LEADERBOARD_SIZE = 30
LEADERBOARD_PAGE = 10


class LeaderboardView(discord.ui.View):
    """Les flèches de /classement_duel.

    Tout le monde peut tourner les pages : le classement est public, n'importe quel
    lecteur doit pouvoir y chercher sa place.
    """

    def __init__(self, pages):
        super().__init__(timeout=180)
        self.pages = pages
        self.page = 0
        self.message = None
        self._sync()

    def _sync(self):
        self.prev_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page >= len(self.pages) - 1
        self.page_btn.label = f"{self.page + 1}/{len(self.pages)}"

    async def _show(self, interaction, page):
        self.page = max(0, min(page, len(self.pages) - 1))
        self._sync()
        await interaction.response.edit_message(embed=self.pages[self.page], view=self)

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.grey)
    async def prev_btn(self, interaction, button):
        await self._show(interaction, self.page - 1)

    # Simple compteur : désactivé, il ne fait qu'afficher la page courante.
    @discord.ui.button(label="1/1", style=discord.ButtonStyle.grey, disabled=True)
    async def page_btn(self, interaction, button):
        pass

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.grey)
    async def next_btn(self, interaction, button):
        await self._show(interaction, self.page + 1)

    async def on_timeout(self):
        # La page affichée reste lisible ; seules les flèches, devenues muettes, partent.
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


class DuelCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.all_cards = load_cards_data()
        # Saison EFFECTIVE, pas la constante : si les cartes de la saison n'ont pas
        # encore ete publiees, on suit celle qui l'est (cf saison_en_cours).
        self.saison = saison_en_cours(self.all_cards)
        self.card_map = {}
        for c in self.all_cards:
            self.card_map[c["id"]] = c
            self.card_map[str(c["id"])] = c
        # Journées déjà soldées pendant CETTE session : évite de re-scanner la même
        # semaine tous les quarts d'heure. Volontairement pas persisté — après un
        # redémarrage on repasse dessus, et le verrou SQL refuse le double paiement.
        self._settled_days = set()
        # Fil du jour, par salon : {channel_id: (nom_du_jour, Thread)}. Le nom porte
        # la date, donc l'entrée de la veille se fait remplacer d'elle-même.
        self._daily_thread = {}
        # Deux matchs qui se terminent dans la même seconde ne doivent pas créer
        # deux fils concurrents pour la même journée.
        self._thread_lock = asyncio.Lock()

    def jouable(self, card):
        """Une carte est alignable en duel si elle est de la saison EN COURS.

        Les cartes des saisons passees restent dans la collection — c'est l'archive —
        mais ne descendent plus sur le terrain : sinon un ancien alignerait d'entree
        une equipe complete heritee de la saison 1, contre laquelle un nouveau ne
        peut rien. Les cartes Noel restent exclues, c'est une promo."""
        return bool(card) and card.get("rarete") != "Noël" and saison_de(card) == self.saison

    def get_card(self, cid):
        return self.card_map.get(cid) or self.card_map.get(str(cid))

    def playable_count(self, user_id):
        """Nombre de cartes DISTINCTES alignables par ce joueur.

        Distinctes, car `auto_lineup` dédoublonne par id : posséder trois
        exemplaires de la même carte ne remplit pas trois postes, seulement un.
        Compter les lignes de `user_cards` annoncerait donc des équipes complètes
        qui ne le sont pas.
        """
        return len({cid for cid in database.get_user_collection(user_id)
                    if self.jouable(self.get_card(cid))})

    def has_playable_cards(self, user_id):
        """True si le joueur peut aligner au moins une carte. Suffisant pour
        s'entraîner contre le bot, pas pour un vrai duel (cf `missing_slots`)."""
        return self.playable_count(user_id) > 0

    def missing_slots(self, user_id):
        """Cartes manquantes pour remplir les 7 postes. 0 = équipe complète.

        C'est le ticket d'entrée du duel, des DEUX côtés. Un joueur à trois cartes
        défendait avec quatre postes vides, et un poste vide vaut une Commune sans
        club ni bonus : sa défense était un cadeau, pas un match. L'attaquant y
        gagnait un adversaire distinct à moindres frais, et lui ne récoltait que
        des MP de défaite.
        """
        return max(0, len(E.SLOTS) - self.playable_count(user_id))

    async def cog_app_command_error(self, interaction, error):
        msg = error.user_message if isinstance(error, BetaLocked) else None
        if msg is None and isinstance(error, app_commands.CheckFailure):
            msg = "🔒 Action non autorisée."
        if msg is None:
            raise error
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    # --- Compositions ---
    def auto_lineup(self, user_id):
        """Meilleure compo possible avec la collection du joueur (`E.best_lineup`).
        Retourne {slot: card_dict | None}.

        C'est AUSSI la compo de défense en duel asymétrique : elle ne demande aucune
        action au joueur, suit sa collection sans qu'il y pense, et ne peut pas être
        bradée volontairement pour offrir des victoires.

        L'optimisation est déléguée au moteur : elle raisonne sur la compo ENTIÈRE et
        non poste par poste. Un glouton « la meilleure carte restante pour ce poste »
        déraillait, l'écart de rareté pesant plus lourd que le bonus de poste — c'est
        ce qui alignait des joueurs hors poste alors que le titulaire était dispo.
        """
        seen, cards = set(), []
        for cid in database.get_user_collection(user_id):
            if cid in seen:
                continue
            seen.add(cid)
            card = self.get_card(cid)
            if self.jouable(card):
                cards.append(card)
        return E.best_lineup(cards)

    def defense_lineup(self, user_id):
        """Équipe qui défend quand ce joueur est attaqué en son absence."""
        return self.auto_lineup(user_id)

    def sparring_lineup(self, rarete):
        """Équipe synthétique du bot pour un entraînement : une carte de `rarete`
        par poste, à son poste naturel quand le pool le permet (donc bonus ×1.4).
        Les cartes sortent de cards.json, pas d'une collection : rien en base."""
        pool = [c for c in self.all_cards if c.get("rarete") == rarete and self.jouable(c)]
        lineup = {s: None for s in E.SLOTS}
        used = set()
        for slot in E.SLOTS:
            # d'abord une carte dont c'est le poste naturel, sinon n'importe laquelle
            for natural in (True, False):
                picks = [c for c in pool if id(c) not in used
                         and (E.normalize_poste(c.get("poste")) == slot) == natural]
                if picks:
                    card = random.choice(picks)
                    lineup[slot] = card
                    used.add(id(card))
                    break
        return lineup

    def initial_lineup(self, user_id):
        """Compo préremplie de l'attaquant : dernière compo jouée (cartes encore
        possédées), sinon compo auto."""
        last = database.get_last_duel_lineup(user_id) or {}
        owned = {str(cid) for cid in database.get_user_collection(user_id)}
        lineup = {s: None for s in E.SLOTS}
        for slot in E.SLOTS:
            cid = last.get(slot)
            card = self.get_card(cid) if cid is not None else None
            if self.jouable(card) and str(card["id"]) in owned:
                lineup[slot] = card
        if not any(lineup.values()):
            lineup = self.auto_lineup(user_id)
        return lineup

    def purge_unowned(self, session):
        """Retire de la compo de l'attaquant les cartes qu'il ne possède plus.

        La compo est préparée pendant plusieurs minutes, et rien n'empêche un
        `/echange` en parallèle : sans ce contrôle au lancement, une carte cédée
        pouvait encore jouer — et deux comptes jouer la même carte au même moment.
        Retourne les noms des cartes retirées (liste vide si tout est en ordre)."""
        owned = {str(cid) for cid in database.get_user_collection(session.attacker.id)}
        partis = []
        for slot, card in list(session.lineup_a.items()):
            if card and str(card["id"]) not in owned:
                session.lineup_a[slot] = None
                partis.append(card["nom"])
        if partis:
            # La référence « optimale » contenait peut-être la carte partie.
            session.lineup_best = self.auto_lineup(session.attacker.id)
        return partis

    @staticmethod
    def unowned_message(partis):
        s = "s" if len(partis) > 1 else ""
        verbe = "ne sont" if s else "n'est"
        return (f"⚠️ {', '.join(f'**{n}**' for n in partis)} {verbe} "
                f"plus dans ta collection : carte{s} retirée{s} de ta compo. "
                f"Vérifie ton équipe, puis relance l'attaque.")

    def _lineup_card_ids(self, lineup):
        return {slot: (card["id"] if card else None) for slot, card in lineup.items()}

    def _mvp(self, lineup):
        best, best_note = None, -1.0
        for slot, card in lineup.items():
            if not card:
                continue
            note = E.card_note(card, slot)
            if note > best_note:
                best, best_note = card, note
        return best

    @app_commands.command(name="defi", description="Attaquer un autre joueur — il n'a pas besoin d'être connecté.")
    @app_commands.describe(membre="Le joueur à attaquer (les testeurs peuvent viser le bot pour s'entraîner)",
                           amical="Match amical : ni Elo, ni pack, et hors quota quotidien",
                           difficulte="Entraînement contre le bot : rareté de son équipe")
    @app_commands.choices(difficulte=[app_commands.Choice(name=r, value=r) for r in SPAR_RARITIES])
    @beta_guard()
    async def defi(self, interaction: discord.Interaction, membre: discord.Member,
                   amical: bool = False, difficulte: app_commands.Choice[str] = None):
        attacker, defender = interaction.user, membre
        # Viser le bot lance un ENTRAÎNEMENT solo, réservé aux testeurs : il joue une
        # équipe synthétique, et rien n'est enregistré.
        sparring = defender.id == self.bot.user.id and is_tester(attacker.id)
        if defender.bot and not sparring:
            return await interaction.response.send_message("Tu ne peux pas défier un bot.", ephemeral=True)
        if defender.id == attacker.id:
            return await interaction.response.send_message("Tu ne peux pas te défier toi-même.", ephemeral=True)
        # Seul l'attaquant est verrouillé : la cible, absente, n'a rien à bloquer et
        # peut parfaitement être attaquée par plusieurs joueurs en même temps.
        if attacker.id in ACTIVE_DUELISTS:
            return await interaction.response.send_message(
                "Tu prépares déjà une attaque, termine-la d'abord.", ephemeral=True)

        if not self.has_playable_cards(attacker.id):
            return await interaction.response.send_message("Tu n'as pas encore de cartes jouables.", ephemeral=True)

        if sparring:
            rarete = difficulte.value if difficulte else SPAR_DEFAULT_RARITY
            session = DuelSession(attacker, defender, ranked=False,
                                  lineup_a=self.initial_lineup(attacker.id),
                                  lineup_d=self.sparring_lineup(rarete),
                                  sparring=True,
                                  lineup_best=self.auto_lineup(attacker.id))
            ACTIVE_DUELISTS.add(attacker.id)
            view = DuelPrepView(self, session)
            await self._open_prep(interaction, view, view.build_embed())
            return

        # ÉQUIPE COMPLÈTE des deux côtés : c'est le prérequis d'un vrai duel.
        # L'entraînement contre le bot, lui, reste ouvert à toute collection — on
        # s'entraîne justement pour combler les trous, et rien n'y est enregistré.
        manque = self.missing_slots(attacker.id)
        if manque:
            s_m = "s" if manque > 1 else ""
            return await interaction.response.send_message(
                f"⛔ Il te manque **{manque} carte{s_m}** de la saison en cours pour aligner "
                f"une équipe complète ({len(E.SLOTS)} postes). Ouvre des packs avec `/pack` "
                f"et `/ouvrir`, ou complète ta collection avec `/echange`.", ephemeral=True)

        manque_d = self.missing_slots(defender.id)
        if manque_d:
            s_d = "s" if manque_d > 1 else ""
            return await interaction.response.send_message(
                f"🛡️ {defender.display_name} ne peut pas encore aligner une équipe complète "
                f"(il lui manque **{manque_d} carte{s_d}**) : impossible de l'attaquer.\n"
                f"Une collection qui débute n'est pas un adversaire, c'est une victime.",
                ephemeral=True)

        ranked = not amical
        soft_note = ""
        if ranked:
            elo_a, elo_d = database.get_user_elo(attacker.id), database.get_user_elo(defender.id)
            if not E.within_band(elo_a, elo_d, DUEL_ELO_BAND):
                # Bande DOUCE : le duel classé reste possible, mais avec un K réduit.
                soft_note = (f"\n⚖️ Écart d'Elo important ({elo_a} vs {elo_d}, bande ±{DUEL_ELO_BAND}) : "
                             f"attaque **hors bande** — gain d'Elo réduit.")
            since = _today_start_iso()

            # Le plafond de la JOURNÉE passe avant celui de la cible : inutile de
            # renvoyer le joueur vers un autre adversaire s'il n'a plus de match à jouer.
            matchs, battus, _packs = self._daily_status(attacker.id, since)
            if matchs >= DAILY_MATCH_CAP:
                return await interaction.response.send_message(
                    f"🏁 Journée terminée : tes **{DAILY_MATCH_CAP} matchs classés** sont joués.\n"
                    f"{self._daily_progress_text(matchs, battus)}\n\n"
                    f"Tu peux continuer en **amical** — sans Elo, et sans pack.", ephemeral=True)

            if database.count_ranked_attacks_between(attacker.id, defender.id, since) >= DAILY_PAIR_CAP:
                return await interaction.response.send_message(
                    f"🚫 Tu as déjà attaqué {defender.display_name} {DAILY_PAIR_CAP} fois en classé "
                    f"aujourd'hui. Vise quelqu'un d'autre, ou joue en **amical**.", ephemeral=True)

            # Avertissement, pas blocage : la 2ᵉ attaque reste utile pour l'Elo, et
            # c'est la seule façon de rattraper une cible qu'on avait ratée. Mais si
            # on l'a DÉJÀ battue, le match ne rapportera aucun pack — mieux vaut le
            # savoir avant de composer son équipe qu'après le coup de sifflet final.
            if database.count_ranked_attacks_between(
                    attacker.id, defender.id, since, wins_only=True):
                soft_note += (f"\n♻️ Tu as déjà battu {defender.display_name} aujourd'hui : "
                              f"ce match jouera l'Elo, mais **ne comptera pas** pour les packs "
                              f"(un adversaire ne compte qu'une fois).")

        ACTIVE_DUELISTS.add(attacker.id)
        # La défense est FIGÉE ici : la puissance annoncée est celle qui sera jouée,
        # même si la cible ouvre un pack pendant que l'attaquant compose.
        # `lineup_best` est calcule UNE fois ici, comme la defense adverse : le
        # picker s'en sert comme repere a chaque clic, et le recalculer a chaque
        # rafraichissement relirait la collection sept fois pour rien.
        session = DuelSession(attacker, defender, ranked,
                              lineup_a=self.initial_lineup(attacker.id),
                              lineup_d=self.defense_lineup(defender.id),
                              lineup_best=self.auto_lineup(attacker.id))
        view = DuelPrepView(self, session)
        e = view.build_embed()
        if soft_note:
            e.description += f"\n{soft_note}"
        await self._open_prep(interaction, view, e)

    async def _open_prep(self, interaction, view, embed):
        """Publie le message de préparation. Si Discord refuse l'envoi, on RELÂCHE le
        verrou : sans ça l'attaquant resterait bloqué jusqu'au redémarrage du bot,
        sans aucun message à annuler."""
        try:
            # ephemeral : composer son équipe ne regarde que l'attaquant. Le salon ne
            # verra que le résultat, une fois le match joué — un message par duel au
            # lieu de deux, et plus aucun bouton public à expliquer.
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            view.message = await interaction.original_response()
            view.origin_channel = interaction.channel
        except discord.HTTPException:
            view._cleanup()
            view.stop()
            raise

    async def play_match(self, view: "DuelPrepView"):
        """Simule, applique l'Elo de l'attaquant, enregistre, affiche la feuille complète
        à l'attaquant, publie le résumé dans le fil du jour, et envoie son compte-rendu
        au défenseur absent.

        Aucun crédit ici : les packs se calculent sur le bilan du jour et sont versés
        par `daily_packs_loop`. Ce que le joueur voit en fin de match n'est donc qu'un
        état d'avancement, pas un gain."""
        s = view.s
        try:
            a, d = s.attacker, s.defender
            lu_a, lu_d = s.lineup_a, s.lineup_d
            pow_a, det_a = E.team_power(lu_a)
            pow_d, det_d = E.team_power(lu_d)

            s_a, s_d, half, overtime, formes = E.simulate_match(pow_a, pow_d, allow_draw=False)
            winner = a.id if s_a > s_d else d.id if s_d > s_a else None
            mode = "🤖 Entraînement" if s.sparring else ("🏆 Classé" if s.ranked else "🤝 Amical")

            # --- Narration : coup d'envoi → mi-temps → résultat, dans l'éphémère ---
            # view=None : dès le coup d'envoi les boutons DISPARAISSENT. Les griser
            # laissait trois boutons morts sous un match déjà joué, qui ne servaient
            # plus à personne — pas même à l'attaquant.
            kick = discord.Embed(
                title="🟢 Coup d'envoi !",
                description=f"**{a.display_name}** (puissance {round(pow_a)}) attaque "
                            f"**{d.display_name}** (puissance {round(pow_d)})…",
                color=discord.Color.blurple())
            kick.set_footer(text=mode)
            await view.message.edit(embed=kick, view=None)
            await asyncio.sleep(2.5)

            ht = discord.Embed(
                title=f"⏸️ Mi-temps : {half[0]} - {half[1]}",
                description=f"**{a.display_name}** {half[0]} · {half[1]} **{d.display_name}**",
                color=discord.Color.blurple())
            ht.set_footer(text=mode)
            await view.message.edit(embed=ht, view=None)
            await asyncio.sleep(2.5)

            if s.sparring:
                # Entraînement : on ne touche pas à la base (get_user_elo créerait
                # une ligne `users` pour le bot via check_user()).
                elo_a0 = elo_d0 = E.ELO_START
            else:
                elo_a0, elo_d0 = database.get_user_elo(a.id), database.get_user_elo(d.id)
            elo_a1, elo_d1 = elo_a0, elo_d0
            soft = False
            # Seuil de puissance des packs, sur les compos RÉELLEMENT jouées (cf
            # E.PACK_MIN_POWER_RATIO). Figé en base avec le match.
            compte_pack = s.ranked and E.counts_for_packs(pow_a, pow_d)

            if s.ranked:
                # Bande douce : hors bande, le duel compte mais avec un K réduit.
                soft = not E.within_band(elo_a0, elo_d0, DUEL_ELO_BAND)
                k = DUEL_SOFT_K if soft else E.ELO_K
                result_a = 1.0 if winner == a.id else 0.0 if winner == d.id else 0.5
                # ASYMÉTRIE : le défenseur ne perd jamais ; si sa défense tient, il
                # récupère ce que l'attaquant vient de perdre (cf E.elo_apply_duel).
                elo_a1, elo_d1 = E.elo_apply_duel(elo_a0, elo_d0, result_a, k=k)

            duel_id = None
            if not s.sparring:
                # Duel ET Elo dans la même transaction (`apply_elo`) : plus de match
                # qui bouge l'Elo sans laisser de trace dans l'historique.
                # L'id retourné est ce qui rendra la feuille de match rejouable :
                # c'est lui qu'on inscrit au pied du résumé public.
                duel_id = database.record_duel(a.id, d.id, s_a, s_d, winner, s.ranked,
                                               elo_a0, elo_d0, elo_a1, elo_d1,
                                               self._lineup_card_ids(lu_a),
                                               self._lineup_card_ids(lu_d),
                                               formes[0], formes[1],
                                               compte_pack=compte_pack,
                                               apply_elo=s.ranked)

            # --- Embed résultat ---
            ms = " (mort subite)" if overtime else ""
            if winner is None:
                title = f"🤝 Match nul {s_a} - {s_d}"
                color = discord.Color.greyple()
            else:
                win_member = a if winner == a.id else d
                title = f"🏆 {win_member.display_name} l'emporte {max(s_a, s_d)} - {min(s_a, s_d)}{ms} !"
                color = discord.Color.gold()
            e = discord.Embed(title=title, color=color)
            e.add_field(name=f"⚔️ {a.display_name}",
                        value=self._team_summary(lu_a, det_a, s_a, formes[0]), inline=True)
            e.add_field(name=f"🛡️ {d.display_name}",
                        value=self._team_summary(lu_d, det_d, s_d, formes[1]), inline=True)
            mvp = self._mvp(lu_a if s_a >= s_d else lu_d)
            if mvp:
                e.add_field(name="⭐ Homme du match", value=f"{RARITY_EMOJI.get(mvp['rarete'], '🔹')} {mvp['nom']}", inline=False)
            if s.ranked:
                elo_note = " · ⚖️ hors bande (gain d'Elo réduit)" if soft else ""
                e.add_field(name="📊 Elo",
                            value=f"{a.display_name} : {elo_a0} → **{elo_a1}**{elo_note}\n"
                                  f"{d.display_name} : {self._defender_elo_text(elo_d0, elo_d1)}",
                            inline=False)
                # Le duel vient d'être enregistré en base : ce décompte inclut donc
                # le match qu'on est en train d'afficher.
                matchs, battus, _packs = self._daily_status(a.id)
                bilan = self._daily_progress_text(matchs, battus)
                # Une victoire sur une cible déjà battue laisse le compteur immobile.
                # Sans un mot ici, ça se lit comme un bug — c'est exactement le
                # moment où il faut expliquer la règle, pas dans une page d'aide.
                if winner == a.id and database.count_ranked_attacks_between(
                        a.id, d.id, _today_start_iso(), wins_only=True) > 1:
                    bilan += ("\n⚠️ Tu avais **déjà battu ce joueur aujourd'hui** : cette "
                              "victoire compte pour l'Elo, pas pour les packs.")
                elif winner == a.id and not compte_pack:
                    bilan += (f"\n⚠️ Sa défense pesait moins de "
                              f"**{round(E.PACK_MIN_POWER_RATIO * 100)} %** de ton équipe : "
                              f"cette victoire compte pour l'Elo, pas pour les packs.")
                e.add_field(name="🎁 Packs du jour", value=bilan, inline=False)
            else:
                e.set_footer(text="🤖 Entraînement — rien n'est enregistré (ni Elo, ni historique)."
                                  if s.sparring else "Match amical — aucun impact sur l'Elo.")
            await view.message.edit(embed=e, view=None)
            view.stop()

            if not s.sparring:
                # L'attaquant garde la feuille complète ci-dessus, dans son éphémère.
                # Le salon, lui, ne reçoit que deux lignes : c'est ce qui permet
                # d'encaisser des dizaines de matchs par jour sans le noyer.
                # L'entraînement, lui, ne sort jamais en public : c'est un banc d'essai.
                compact = self._compact_result_embed(duel_id, a, d, s_a, s_d, winner,
                                                     overtime, s.ranked, elo_a0, elo_a1, mvp, soft,
                                                     elo_d0=elo_d0, elo_d1=elo_d1)
                await self._publish_result(view.origin_channel, compact, duel_id)
                await self._notify_defender(a, d, s_a, s_d, winner, s.ranked,
                                            elo_gain=elo_d1 - elo_d0)
        finally:
            # Quoi qu'il arrive (exception comprise), on libère l'attaquant.
            view._cleanup()

    # === LA JOURNÉE DE DUEL : plafond de matchs, paliers de packs ===
    #
    # Un match ne crédite plus rien au moment où il se joue — il ne bouge que l'Elo.
    # Ce qui paie, c'est le BILAN de la journée, versé en packs la nuit suivante
    # (cf _settle_day). Les deux helpers ci-dessous sont donc en LECTURE SEULE : ils
    # affichent où en est le joueur, ils ne créditent jamais.

    def _daily_status(self, user_id, since=None):
        """(matchs joués, adversaires distincts battus, packs mérités en l'état).

        Le second terme n'est PAS le nombre de victoires brutes : rebattre la même
        cible dans la journée ne compte qu'une fois (cf `count_beaten_opponents_for`).
        """
        since = since or _today_start_iso()
        matchs = database.count_ranked_attacks_for(user_id, since)
        battus = database.count_beaten_opponents_for(user_id, since)
        return matchs, battus, E.packs_for_wins(battus)

    @staticmethod
    def _daily_progress_text(matchs, battus):
        """Bilan du jour + prochain palier, chiffré en ADVERSAIRES BATTUS.

        On dit « adversaires battus » et jamais « victoires » : c'est ce que le
        barème compte réellement, et le joueur qui vient de rebattre la même cible
        doit comprendre du premier coup d'œil pourquoi son compteur n'a pas bougé.
        Quand les matchs restants ne suffisent plus à décrocher le palier, on le
        dit — mieux vaut une journée annoncée close qu'un espoir entretenu.
        """
        packs = E.packs_for_wins(battus)
        restants = max(0, DAILY_MATCH_CAP - matchs)
        s_b = "s" if battus > 1 else ""
        s_p = "s" if packs > 1 else ""
        lignes = [f"**{battus} adversaire{s_b} battu{s_b}** en {matchs}/{DAILY_MATCH_CAP} matchs "
                  f"→ **{packs} pack{s_p}** cette nuit"]
        palier = E.next_pack_tier(battus)
        if not restants:
            lignes.append("🏁 Journée close : ce bilan est définitif.")
        elif palier is None:
            lignes.append("🏅 Palier maximum : les matchs restants ne jouent plus que l'Elo.")
        else:
            manque, cible = palier
            s_m = "s" if manque > 1 else ""
            s_c = "s" if cible > 1 else ""
            if manque <= restants:
                lignes.append(f"Encore **{manque} adversaire{s_m} différent{s_m}** "
                              f"→ {cible} pack{s_c}.")
            else:
                lignes.append("Le palier suivant n'est plus atteignable aujourd'hui.")
        return "\n".join(lignes)

    # === DISTRIBUTION QUOTIDIENNE DES PACKS ===

    async def cog_load(self):
        self.daily_packs_loop.start()

    async def cog_unload(self):
        self.daily_packs_loop.cancel()

    @tasks.loop(minutes=DAILY_PACKS_CHECK_MINUTES)
    async def daily_packs_loop(self):
        """Solde les journées écoulées : compte les victoires, crédite les packs.

        JAMAIS la journée en cours : tant qu'il reste des matchs à jouer, le bilan
        n'est pas définitif. On part donc de la veille et on remonte jusqu'à
        DAILY_PACKS_CATCHUP_DAYS jours en arrière — c'est ce qui rattrape les nuits
        où le bot était éteint, sans quoi une coupure à minuit volerait une journée
        de jeu à tout le monde.
        """
        aujourdhui = datetime.now(PARIS).date()
        for recul in range(DAILY_PACKS_CATCHUP_DAYS, 0, -1):
            jour = aujourdhui - timedelta(days=recul)
            if jour in self._settled_days:
                continue
            try:
                await self._settle_day(jour)
            except Exception as err:
                # Une journée qui échoue ne doit ni bloquer les autres, ni tuer la
                # boucle : on la laisse hors de _settled_days, elle sera retentée.
                print(f"❌ (DUEL) Packs du {jour} : {type(err).__name__} : {err}")
                continue
            self._settled_days.add(jour)

    @daily_packs_loop.before_loop
    async def before_daily_packs_loop(self):
        await self.bot.wait_until_ready()

    async def _settle_day(self, jour):
        """Crédite les packs mérités par chaque attaquant pour la journée `jour`."""
        debut, fin = _day_bounds(jour)
        for user_id in database.get_ranked_attackers_between(debut, fin):
            battus = database.count_beaten_opponents_for(user_id, debut, fin)
            packs = E.packs_for_wins(battus)
            if not packs:
                continue
            # grant_duel_daily_packs EST le verrou : il ne renvoie True qu'au premier
            # crédit de la journée. Relancer la boucle ne peut donc pas payer deux fois,
            # et le MP ne part qu'avec le crédit réel.
            if database.grant_duel_daily_packs(user_id, jour.isoformat(), battus, packs):
                await self._notify_daily_packs(user_id, jour, battus, packs)

    async def _notify_daily_packs(self, user_id, jour, battus, packs):
        """MP de bilan. Un joueur injoignable (MP fermés, compte parti) ne fait pas
        échouer la distribution : les packs sont déjà crédités, il les verra au
        prochain /ouvrir."""
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
        except (discord.NotFound, discord.HTTPException):
            return
        s_b = "s" if battus > 1 else ""
        s_p = "s" if packs > 1 else ""
        quand = jour.strftime("%d/%m")
        e = discord.Embed(
            title=f"🎁 {packs} pack{s_p} pour ta journée de duels",
            description=f"**{battus} adversaire{s_b} différent{s_b} battu{s_b}** le {quand} "
                        f"→ **{packs} pack{s_p}** crédité{s_p}. À ouvrir avec `/ouvrir`.",
            color=discord.Color.gold())
        e.set_footer(text=f"{DAILY_MATCH_CAP} matchs classés par jour · {E.ladder_text()}")
        try:
            await user.send(embed=e)
        except (discord.Forbidden, discord.HTTPException):
            pass

    @staticmethod
    def _defender_elo_text(avant, apres):
        """La ligne Elo du défenseur sur une feuille de match."""
        if avant is not None and apres is not None and apres > avant:
            return (f"{avant} → **{apres}** (défense tenue : il récupère les points "
                    f"perdus par l'attaquant)")
        return f"{avant} (inchangé — en défense, on ne perd jamais de points)"

    async def _notify_defender(self, a, d, s_a, s_d, winner, ranked, elo_gain=0):
        """Compte-rendu en MP au défenseur absent.

        Plafonné à DEFENSE_DM_CAP par jour : une cible populaire ne doit pas se
        réveiller avec trente MP. Un joueur MP fermés ne fait pas échouer le duel.
        """
        try:
            if database.count_defenses_for(d.id, _today_start_iso(), ranked_only=False) > DEFENSE_DM_CAP:
                return
            held = winner == d.id
            if held:
                title, color = "🛡️ Ta défense a tenu !", discord.Color.green()
            elif winner is None:
                title, color = "🤝 Ta défense a arraché le nul", discord.Color.greyple()
            else:
                title, color = "⚔️ Tu as été attaqué", discord.Color.red()
            desc = (f"**{a.display_name}** t'a attaqué pendant ton absence.\n"
                    f"Ton équipe automatique {'a gagné' if held else 'a fait match nul' if winner is None else 'a perdu'} "
                    f"**{s_d} - {s_a}**.")
            e = discord.Embed(title=title, description=desc, color=color)
            if ranked:
                gain = (f"Ta défense a tenu : **+{elo_gain} Elo**, les points que "
                        f"{a.display_name} vient de perdre. " if elo_gain > 0 else "")
                e.add_field(
                    name="🛡️ Ce que tu risquais",
                    value=f"{gain}En défense tu ne perds **jamais** d'Elo ni de pack, et une "
                          f"défense qui tient te rapporte les points perdus par l'attaquant. "
                          f"Les packs, eux, se gagnent en **attaquant**.",
                    inline=False)
            e.set_footer(text="Enrichis ta collection pour renforcer ta défense automatique, "
                              "et lance tes propres attaques avec /defi.")
            await d.send(embed=e)
        except (discord.Forbidden, discord.HTTPException):
            pass   # MP fermés : tant pis, le résultat reste dans /defenses

    def _team_summary(self, lineup, details, score=None, forme=None):
        """La colonne d'une équipe sur la feuille de match.

        Elle se lit de haut en bas comme un CALCUL : la valeur brute des cartes, puis
        chaque bonus qui la fait bouger, puis la puissance qui en sort. La puissance
        est en DERNIER parce qu'elle est le résultat, pas la donnée de départ.

        Tout est en pourcentages, plus aucun multiplicateur : « ×1.12 » se lit comme
        une ligne de barème interne, « +12 % » comme quelque chose que le joueur a
        gagné. Même raison pour « 3 joueurs » à la place de « max 3 » — « max »
        était un mot d'implémentation.

        `score=None` : hors match (consultation de sa défense).
        `forme=None` : pas de forme du jour à montrer — soit il n'y a pas de match
        derrière, soit c'est un duel joué avant qu'on la stocke. La ligne saute, et
        la puissance affichée redevient celle de la compo au repos.
        """
        raw = details.get("raw_total") or details["base_total"]
        power = details["base_total"] * details["synergy"]
        lines = []
        if score is not None:
            lines.append(f"**Score : {score}**")
        lines.append(f"Valeur des cartes : {round(raw)}")

        postes = E.pct_text(details["base_total"] / raw if raw else 1.0)
        lines.append(f"Postes respectés : {details.get('poste_ok', 0)} sur {len(E.SLOTS)}"
                     + (f" ({postes})" if postes else ""))

        # Le CLUB est nommé, et « à leur poste » rappelle la règle (17 sept. 2026).
        # « 3 joueurs (+12 %) » ne disait ni lesquels ni pourquoi : le joueur voyait
        # un ✗ à un poste et son titulaire sur le banc sans pouvoir relier les deux,
        # et ça remontait en bug. Nommer le club rend la ligne vérifiable d'un coup
        # d'œil sur la compo juste en dessous.
        synergie = E.pct_text(details["synergy"])
        if synergie:
            club = details.get("club")
            lines.append(f"Synergie club : {details['max_club_group']} joueurs"
                         f"{f' de {club}' if club else ''} à leur poste ({synergie})")
        else:
            lines.append("Synergie club : aucune")

        if forme is None:
            lines.append(f"**Puissance : {round(power)}**")
        else:
            lines.append(f"Forme du jour : {E.form_text(forme)}")
            lines.append(f"**Puissance sur le terrain : {round(power * forme)}**")
        lines.append("")
        for slot in E.SLOTS:
            card = lineup.get(slot)
            if card:
                emoji = RARITY_EMOJI.get(card["rarete"], "🔹")
                at_post = "✓" if E.normalize_poste(card.get("poste")) == slot else "✗"
                lines.append(f"`{slot}` {emoji} {card['nom']} {at_post}")
            else:
                lines.append(f"`{slot}` — *(vide)*")
        return "\n".join(lines)

    # === PUBLICATION : deux lignes dans le salon, la feuille complète au bouton ===

    def _compact_result_embed(self, duel_id, a, d, s_a, s_d, winner, overtime,
                              ranked, elo_a0, elo_a1, mvp, soft, elo_d0=None, elo_d1=None):
        """Le résultat tel que le SALON le voit : un titre-score, une ligne de méta.

        L'attaquant est toujours à gauche du score, même quand il perd. Empilés dans
        le fil du jour, quarante résultats se lisent alors comme une colonne de
        scores — et pas comme quarante blocs à déchiffrer un par un.
        """
        # ⚔️ / 🛡️ : les symboles que le cog donne déjà aux deux camps, donc le titre
        # dit d'un coup d'œil QUEL CAMP l'emporte. Surtout pas 🏆 ici : dans tout le
        # bot il signifie « classé » (cf /historique_duel), et il le signifie encore
        # sur la ligne juste en dessous.
        if winner is None:
            icon, color = "🤝", discord.Color.greyple()
        elif winner == a.id:
            icon, color = "⚔️", discord.Color.gold()
        else:
            icon, color = "🛡️", discord.Color.blue()

        bits = ["🏆 Classé" if ranked else "🤝 Amical"]
        if overtime:
            bits.append("⚡ mort subite")
        if ranked:
            # L'Elo du défenseur n'apparaît que s'il a bougé (défense tenue) : sinon
            # ce serait une valeur immobile, ligne après ligne.
            bits.append(f"📊 {elo_a0} → **{elo_a1}** ({elo_a1 - elo_a0:+d})")
            if elo_d0 is not None and elo_d1 is not None and elo_d1 > elo_d0:
                bits.append(f"🛡️ {elo_d1 - elo_d0:+d} en défense")
            if soft:
                bits.append("⚖️ hors bande")
        if mvp:
            bits.append(f"⭐ {mvp['nom']}")

        e = discord.Embed(
            title=f"{icon} {a.display_name} {s_a} – {s_d} {d.display_name}",
            description=" · ".join(bits), color=color)
        if duel_id:
            # Ce pied n'est pas décoratif : c'est là que le bouton relit le n° de match.
            e.set_footer(text=f"Match #{duel_id}")
        return e

    def _lineup_from_ids(self, raw):
        """`lineup1`/`lineup2` de la base ({slot: card_id} en JSON) -> {slot: carte}.

        `jouable()` n'a rien à dire ici : une carte d'une saison passée reste
        affichable, c'est une archive et pas une compo à rejouer."""
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = {}
        raw = raw or {}
        return {slot: self.get_card(raw.get(slot)) for slot in E.SLOTS}

    def _sheet_embed(self, guild, row):
        """La feuille de match complète, reconstruite depuis la base."""
        def nom_de(uid):
            m = guild.get_member(uid) if guild else None
            return m.display_name if m else "Inconnu"

        a_nom, d_nom = nom_de(row["joueur1"]), nom_de(row["joueur2"])
        s_a, s_d = row["score1"], row["score2"]
        lu_a = self._lineup_from_ids(row["lineup1"])
        lu_d = self._lineup_from_ids(row["lineup2"])
        _, det_a = E.team_power(lu_a)
        _, det_d = E.team_power(lu_d)

        if row["gagnant"] is None:
            title, color = f"🤝 Match nul {s_a} - {s_d}", discord.Color.greyple()
        else:
            vainqueur = a_nom if row["gagnant"] == row["joueur1"] else d_nom
            title = f"🏆 {vainqueur} l'emporte {max(s_a, s_d)} - {min(s_a, s_d)} !"
            color = discord.Color.gold()

        e = discord.Embed(title=title, color=color)
        # Duels d'avant le stockage de la forme : `row.get` rend None, la ligne saute.
        e.add_field(name=f"⚔️ {a_nom}",
                    value=self._team_summary(lu_a, det_a, s_a, row.get("forme1")), inline=True)
        e.add_field(name=f"🛡️ {d_nom}",
                    value=self._team_summary(lu_d, det_d, s_d, row.get("forme2")), inline=True)
        mvp = self._mvp(lu_a if s_a >= s_d else lu_d)
        if mvp:
            e.add_field(name="⭐ Homme du match",
                        value=f"{RARITY_EMOJI.get(mvp['rarete'], '🔹')} {mvp['nom']}", inline=False)
        if row["classe"]:
            e.add_field(name="📊 Elo",
                        value=f"{a_nom} : {row['elo1_before']} → **{row['elo1_after']}**\n"
                              f"{d_nom} : {self._defender_elo_text(row['elo2_before'], row['elo2_after'] or row['elo2_before'])}",
                        inline=False)
        else:
            e.set_footer(text="Match amical — aucun impact sur l'Elo.")
        return e

    async def send_match_sheet(self, interaction):
        """Rejoue la feuille complète en ÉPHÉMÈRE, pour qui la demande.

        C'est tout l'équilibre du dispositif : le détail n'a pas disparu, il a
        simplement cessé d'être imposé aux quarante autres lecteurs du fil."""
        duel_id = None
        if interaction.message and interaction.message.embeds:
            trouve = _MATCH_RE.search(interaction.message.embeds[0].footer.text or "")
            if trouve:
                duel_id = int(trouve.group(1))
        row = database.get_duel(duel_id) if duel_id else None
        if not row:
            return await interaction.response.send_message(
                "Feuille de match introuvable.", ephemeral=True)
        await interaction.response.send_message(
            embed=self._sheet_embed(interaction.guild, row), ephemeral=True)

    async def _results_destination(self, channel):
        """Où publier un résultat : le FIL du jour, sinon le salon lui-même.

        Le fil est ce qui rend la chose tenable à l'échelle : il n'occupe qu'UNE
        ligne dans le salon quel que soit le nombre de matchs qu'il contient, et il
        s'archive tout seul après 24 h. Si quoi que ce soit échoue (droit manquant,
        salon introuvable), on retombe sur le salon : un problème de RANGEMENT ne
        doit jamais empêcher la publication d'un duel déjà joué.
        """
        if DUEL_CHANNEL_ID:
            channel = self.bot.get_channel(DUEL_CHANNEL_ID) or channel
        if channel is None or not DUEL_USE_THREAD:
            return channel
        if not isinstance(channel, discord.TextChannel):
            return channel      # déjà un fil, un forum, un MP : on publie tel quel

        nom = _thread_name_for()
        async with self._thread_lock:
            nom_cache, fil_cache = self._daily_thread.get(channel.id, (None, None))
            if nom_cache == nom and fil_cache is not None:
                return fil_cache
            # Après un redémarrage le cache est vide : on récupère le fil du jour
            # déjà ouvert au lieu d'en créer un second.
            fil = next((t for t in channel.threads if t.name == nom and not t.archived), None)
            if fil is None:
                try:
                    fil = await channel.create_thread(
                        name=nom, type=discord.ChannelType.public_thread,
                        auto_archive_duration=1440, reason="Fil quotidien des duels")
                except (discord.Forbidden, discord.HTTPException):
                    return channel
            self._daily_thread[channel.id] = (nom, fil)
            return fil

    async def _publish_result(self, origin_channel, embed, duel_id):
        """Publie le résumé public.

        Un échec ne casse rien de VITAL — le duel est enregistré, l'Elo appliqué et
        l'attaquant a lu sa feuille de match — mais perdre le résumé priverait le
        salon du seul signal social du duel. D'où le repli : si le fil refuse
        l'envoi (droit manquant, fil verrouillé), on publie dans le salon parent et
        on oublie ce fil, pour ne pas rejouer l'échec au match suivant.
        """
        if origin_channel is None:
            return
        view = MatchSheetView(self) if duel_id else None
        try:
            dest = await self._results_destination(origin_channel)
        except (discord.Forbidden, discord.HTTPException):
            dest = origin_channel
        try:
            return await dest.send(embed=embed, view=view)
        except (discord.Forbidden, discord.HTTPException):
            parent = getattr(dest, "parent", None) or origin_channel
            if parent is None or parent.id == dest.id:
                return
            self._daily_thread.pop(parent.id, None)
        try:
            await parent.send(embed=embed, view=view)
        except (discord.Forbidden, discord.HTTPException):
            pass

    @app_commands.command(name="ma_defense", description="Voir l'équipe qui te défend quand on t'attaque.")
    @beta_guard()
    async def ma_defense(self, interaction: discord.Interaction):
        """La défense étant automatique, il faut au moins pouvoir la consulter :
        c'est ce qui rend lisible le lien « ouvrir des packs → mieux se défendre »."""
        manque = self.missing_slots(interaction.user.id)
        if not self.has_playable_cards(interaction.user.id):
            return await interaction.response.send_message(
                "Tu n'as aucune carte jouable : personne ne peut t'attaquer pour l'instant.", ephemeral=True)
        lineup = self.defense_lineup(interaction.user.id)
        pow_, det = E.team_power(lineup)
        # Une collection incomplète est INTOUCHABLE : on l'annonce comme une
        # protection assortie d'un objectif chiffré, pas comme un manque.
        if manque:
            s_m = "s" if manque > 1 else ""
            desc = (f"🔒 Personne ne peut t'attaquer : il te manque **{manque} carte{s_m}** "
                    f"pour aligner les {len(E.SLOTS)} postes. Ta collection est protégée "
                    f"le temps de la compléter — et c'est aussi le moment où tu pourras "
                    f"attaquer à ton tour.")
        else:
            desc = ("C'est cette équipe qui joue quand un autre joueur t'attaque, "
                    "même hors ligne. Elle se met à jour toute seule quand ta collection grandit.")
        e = discord.Embed(
            title="🛡️ Ta défense automatique",
            description=desc,
            color=discord.Color.blurple())
        e.add_field(name="Composition", value=self._team_summary(lineup, det), inline=False)
        e.set_footer(text=f"Puissance {round(pow_)} · Elo {database.get_user_elo(interaction.user.id)} "
                          f"· en défense, tu ne perds jamais d'Elo")
        await interaction.response.send_message(embed=e, ephemeral=True)

    @app_commands.command(name="defenses", description="Les dernières attaques subies par un joueur.")
    @app_commands.describe(membre="Joueur à consulter (toi par défaut)")
    @beta_guard()
    async def defenses(self, interaction: discord.Interaction, membre: discord.Member = None):
        target = membre or interaction.user
        duels = database.get_user_defenses(target.id, limit=10)
        if not duels:
            return await interaction.response.send_message(
                f"{target.display_name} n'a encore subi aucune attaque.", ephemeral=True)
        held = sum(1 for d in duels if d["gagnant"] == target.id)
        lines = []
        for d in duels:
            att = interaction.guild.get_member(d["joueur1"]) if interaction.guild else None
            att_name = att.display_name if att else "Inconnu"
            res = "🟢" if d["gagnant"] == target.id else "⚪" if d["gagnant"] is None else "🔴"
            mode = "🏆" if d["classe"] else "🤝"
            lines.append(f"{res} {mode} `{_fmt_date(d['created_at'])}` attaqué par **{att_name}** — "
                         f"{d['score2']}-{d['score1']}")
        e = discord.Embed(title=f"🛡️ Défenses de {target.display_name}",
                          description="\n".join(lines), color=discord.Color.blurple())
        e.set_footer(text=f"{held}/{len(duels)} défenses tenues · en défense on ne perd jamais "
                          f"d'Elo, et une défense qui tient en rapporte")
        await interaction.response.send_message(embed=e)

    @app_commands.command(name="historique_duel", description="Les derniers duels d'un joueur.")
    @app_commands.describe(membre="Joueur à consulter (toi par défaut)")
    @beta_guard()
    async def historique_duel(self, interaction: discord.Interaction, membre: discord.Member = None):
        target = membre or interaction.user
        duels = database.get_user_duels(target.id, limit=10)
        if not duels:
            return await interaction.response.send_message(
                f"{target.display_name} n'a encore joué aucun duel.", ephemeral=True)
        lines = []
        for d in duels:
            is_att = d["joueur1"] == target.id
            my_score = d["score1"] if is_att else d["score2"]
            opp_score = d["score2"] if is_att else d["score1"]
            opp_id = d["joueur2"] if is_att else d["joueur1"]
            opp = interaction.guild.get_member(opp_id) if interaction.guild else None
            opp_name = opp.display_name if opp else "Inconnu"
            res = "🟢" if d["gagnant"] == target.id else "⚪" if d["gagnant"] is None else "🔴"
            mode = "🏆" if d["classe"] else "🤝"
            role = "⚔️ vs" if is_att else "🛡️ attaqué par"
            delta = ""
            if d["classe"] and d["elo1_after"] is not None:
                diff = (d["elo1_after"] - d["elo1_before"]) if is_att else (d["elo2_after"] - d["elo2_before"])
                delta = f" · {'+' if diff >= 0 else ''}{diff} Elo" if diff else ""
            lines.append(f"{res} {mode} `{_fmt_date(d['created_at'])}` {role} **{opp_name}** — "
                         f"{my_score}-{opp_score}{delta}")
        e = discord.Embed(title=f"📜 Derniers duels de {target.display_name}",
                          description="\n".join(lines), color=discord.Color.blurple())
        e.set_footer(text=f"Elo actuel : {database.get_user_elo(target.id)} · ⚔️ attaque · 🛡️ défense")
        await interaction.response.send_message(embed=e)

    @app_commands.command(name="classement_duel", description="Classement Elo des duels.")
    @beta_guard()
    async def classement_duel(self, interaction: discord.Interaction):
        data = database.get_duel_leaderboard(limit=LEADERBOARD_SIZE)
        if not data:
            return await interaction.response.send_message("Aucun duel classé pour l'instant.", ephemeral=True)
        lines = []
        for i, row in enumerate(data, 1):
            m = interaction.guild.get_member(row["user_id"]) if interaction.guild else None
            name = m.display_name if m else "Inconnu"
            medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"#{i}"
            defense = (f" · 🛡️ {row['defenses_tenues']}/{row['defenses']}"
                       if row.get("defenses") else "")
            lines.append(f"{medal} **{name}** — {row['elo']} Elo "
                         f"(⚔️ {row['victoires']}/{row['matchs']} V{defense})")
        footer = (f"Saison en cours · les packs se gagnent à l'attaque · "
                  f"🛡️ défenses tenues (elles rapportent de l'Elo, jamais n'en coûtent) · "
                  f"{E.ladder_text()}")
        pages = []
        for start in range(0, len(lines), LEADERBOARD_PAGE):
            e = discord.Embed(title="🏆 Classement des duels",
                              description="\n".join(lines[start:start + LEADERBOARD_PAGE]),
                              color=discord.Color.gold())
            e.set_footer(text=footer)
            pages.append(e)
        if len(pages) == 1:
            return await interaction.response.send_message(embed=pages[0])
        view = LeaderboardView(pages)
        await interaction.response.send_message(embed=pages[0], view=view)
        view.message = await interaction.original_response()


async def setup(bot):
    cog = DuelCog(bot)
    await bot.add_cog(cog)
    # Vue persistante : sans ce ré-enregistrement au démarrage, tous les boutons
    # « Feuille de match » déjà publiés deviendraient muets au premier redémarrage.
    bot.add_view(MatchSheetView(cog))
