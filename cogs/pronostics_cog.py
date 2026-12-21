import discord
from discord.ext import commands, tasks
import database
from datetime import datetime, timezone, timedelta, date
import asyncio
import os
import pytz
from discord import app_commands
from utils import vedette

# Configuration (inchangée)
PRONO_CHANNEL_ID = 1398822619809185895
ANNONCE_CHANNEL_ID = 1398822619809185895
POINTS_BON_PRONO = 50
# Bonus si la tranche d'écart est la bonne (en plus du bon vainqueur).
BONUS_ECART = int(os.getenv("PRONO_BONUS_ECART", "25"))
# Bonus versé quand la série de bons pronos ATTEINT cette longueur.
SERIES = {3: 25, 5: 50, 10: 150}
# Boutons d'écart, traités par on_interaction : ils survivent aux redémarrages.
ECART_CUSTOM_ID = "pronos:ecart"

# Emojis (inchangés)
EMOJI_VICTOIRE_1 = "1️⃣"
EMOJI_NUL = "❌"
EMOJI_VICTOIRE_2 = "2️⃣"
PRONO_EMOJIS = [EMOJI_VICTOIRE_1, EMOJI_NUL, EMOJI_VICTOIRE_2]
PRONO_MAPPING = { EMOJI_VICTOIRE_1: "1", EMOJI_NUL: "N", EMOJI_VICTOIRE_2: "2" }

# Mots-clés qui, en premier argument de !cg ou !userpronos, demandent tout
# l'historique au lieu de la seule saison en cours.
MOTS_CLES_ARCHIVE = ("archive", "tout", "all", "histoire", "total")


def _date_lisible(iso):
    """'2026-09-01' -> '01/09/2026'. Rend la chaîne telle quelle si elle n'est pas
    une date ISO (la constante est surchargeable par variable d'environnement)."""
    try:
        return datetime.fromisoformat(iso).strftime('%d/%m/%Y')
    except (TypeError, ValueError):
        return str(iso)


# --- Classement général paginé (!cg) ---
# Dix joueurs par page, comme /classement_duel, mais sans plafond : chaque
# pronostiqueur classé doit pouvoir retrouver sa place.
CG_PAR_PAGE = 10
# Préfixe du custom_id des flèches. La suite du custom_id porte TOUT l'état de la
# page visée (n° de page, portée, compétition) : le bot ne garde rien en mémoire,
# donc les flèches répondent encore des mois plus tard, après n'importe quel
# redémarrage. discord.py 2.3 n'a pas `DynamicItem` pour relire un custom_id
# variable : c'est le listener on_interaction du cog qui s'en charge.
CG_CUSTOM_ID = "pronos:cg"


def _cg_custom_id(page, archive, competition):
    # La compétition passe en dernier : elle seule peut contenir un « : ».
    return f"{CG_CUSTOM_ID}:{page}:{int(archive)}:{competition or ''}"


def _cg_lire_custom_id(custom_id):
    """Inverse de _cg_custom_id : (page, archive, competition), ou None si le
    custom_id n'est pas celui d'une flèche de !cg."""
    if not custom_id.startswith(CG_CUSTOM_ID + ":"):
        return None
    try:
        page, archive, competition = custom_id[len(CG_CUSTOM_ID) + 1:].split(":", 2)
        return int(page), archive == "1", competition or None
    except ValueError:
        return None


def _cg_view(page, nb_pages, archive, competition):
    """Les flèches de !cg, ou None s'il n'y a qu'une page.

    Tout le monde peut tourner les pages : le classement est public, n'importe quel
    lecteur doit pouvoir y chercher sa place. Les boutons n'ont volontairement aucun
    callback : avant comme après un redémarrage, c'est on_interaction qui répond.
    """
    if nb_pages <= 1:
        return None
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(
        emoji="◀️", style=discord.ButtonStyle.grey, disabled=page == 0,
        custom_id=_cg_custom_id(page - 1, archive, competition)))
    # Simple compteur : désactivé, il ne fait qu'afficher la page courante.
    view.add_item(discord.ui.Button(
        label=f"{page + 1}/{nb_pages}", style=discord.ButtonStyle.grey, disabled=True))
    view.add_item(discord.ui.Button(
        emoji="▶️", style=discord.ButtonStyle.grey, disabled=page >= nb_pages - 1,
        custom_id=_cg_custom_id(page + 1, archive, competition)))
    return view


def _ecart_view(match_id):
    view = discord.ui.View(timeout=None)
    for tranche in database.TRANCHES_ECART:
        view.add_item(discord.ui.Button(
            label=f"{tranche} buts", emoji="📏", style=discord.ButtonStyle.grey,
            custom_id=f"{ECART_CUSTOM_ID}:{match_id}:{tranche}"))
    return view


class PronosticsCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.check_pronos_closure.start()
        # On remplace les tâches de journée par une tâche hebdomadaire
        self.publish_weekly_summary.start()
        self.vedette_loop.start()
        
    def cog_unload(self):
        self.check_pronos_closure.cancel()
        self.publish_weekly_summary.cancel()
        self.vedette_loop.cancel()

    def _prono_embed(self, match_data, est_vedette=False):
        quand = match_data['date_match']
        if isinstance(quand, str):
            quand = datetime.fromisoformat(quand)
        if quand.tzinfo is None:
            quand = quand.replace(tzinfo=timezone.utc)
        eq1, eq2 = match_data['equipe1'], match_data['equipe2']
        embed = discord.Embed(
            title=f"{'⭐' if est_vedette else '🏐'} {eq1} vs {eq2}",
            description=(
                ("**MATCH DE LA SEMAINE : points doublés !**\n" if est_vedette else "")
                + f"**Date :** {quand.astimezone(pytz.timezone('Europe/Paris')).strftime('%d/%m/%Y à %H:%M')}\n\n"
                "Cliquez sur une réaction pour pronostiquer :\n"
                f"{EMOJI_VICTOIRE_1} = Victoire **{eq1}**\n"
                f"{EMOJI_NUL} = Match nul\n"
                f"{EMOJI_VICTOIRE_2} = Victoire **{eq2}**\n\n"
                f"📏 En option, choisissez l'écart au score : **+{BONUS_ECART * (2 if est_vedette else 1)} pts** "
                "si le vainqueur est bon aussi."
            ),
            color=discord.Color.gold() if est_vedette else discord.Color.blue(),
            timestamp=quand
        )
        embed.set_footer(text="Pronostics ouverts jusqu'à 5 min avant le match")
        return embed

    async def create_prono_message(self, channel, match_data):
        """Crée un message de pronostic pour un match (sans la notion de journée)."""
        en_base = database.get_match_by_id(match_data['id'])
        embed = self._prono_embed(match_data, bool(en_base and en_base['vedette']))
        message = await channel.send(embed=embed, view=_ecart_view(match_data['id']))
        for emoji in PRONO_EMOJIS:
            await message.add_reaction(emoji)
        database.save_prono_message(match_data['id'], message.id, channel.id)
        return message

    # --- Match de la semaine ---

    def _semaine(self, jour):
        """[lundi, lundi suivant[ de la semaine de `jour`."""
        lundi, dimanche = database.get_week_dates(jour)
        return lundi, dimanche + timedelta(days=1)

    @tasks.loop(hours=1)
    async def vedette_loop(self):
        """Désigne le match de la semaine en cours s'il n'y en a pas encore.

        Pas avant le lundi : le scraping ne voit que 7 jours devant lui, choisir plus
        tôt reviendrait à choisir parmi les seuls matchs du début de semaine."""
        try:
            debut, fin = self._semaine(datetime.now(pytz.timezone('Europe/Paris')).date())
            events_cog = self.bot.get_cog('EventsCog')
            if not events_cog or database.get_vedette_between(debut, fin):
                return
            matchs = database.get_open_matches_between(debut, fin, events_cog.DISCORD_COMPETITIONS_NAMES)
            # Au moins 6 h pour pronostiquer après l'annonce.
            limite = datetime.now(timezone.utc) + timedelta(hours=6)
            matchs = [m for m in matchs if datetime.fromisoformat(m['date_match']) > limite]
            collection = self.bot.get_cog('CollectionCog')
            forces = vedette.force_des_clubs(collection.cards_saison if collection else [])
            choix = vedette.choisir(matchs, forces)
            if choix:
                await self._designer_vedette(choix, debut, fin)
        except Exception as e:
            print(f"❌ (PRONOS) Match de la semaine : {type(e).__name__} : {e}")

    async def _designer_vedette(self, match, debut, fin):
        ancienne = database.get_vedette_between(debut, fin)
        database.set_vedette(match['id'], debut, fin)
        if ancienne and ancienne['id'] != match['id']:
            await self._rafraichir_prono(ancienne, False)
        message = await self._rafraichir_prono(match, True)
        channel = self.bot.get_channel(PRONO_CHANNEL_ID)
        if channel:
            lien = f"\n➡️ [Pronostiquer]({message.jump_url})" if message else ""
            await channel.send(embed=discord.Embed(
                title="⭐ Match de la semaine",
                description=f"**{match['equipe1']} vs {match['equipe2']}** : "
                            f"les points de ce match sont **doublés** !{lien}",
                color=discord.Color.gold()))

    async def _rafraichir_prono(self, match, est_vedette):
        """Réécrit le message de prono d'un match. None s'il n'est pas encore posté
        (il le sera avec la bonne mention) ou s'il a disparu."""
        info = database.get_prono_message(match['id'])
        channel = self.bot.get_channel(info['channel_id']) if info else None
        if not channel:
            return None
        try:
            message = await channel.fetch_message(info['message_id'])
            return await message.edit(embed=self._prono_embed(match, est_vedette),
                                      view=_ecart_view(match['id']))
        except discord.HTTPException as e:
            print(f"❌ (PRONOS) Message du match {match['id']} non mis à jour : {e}")
            return None

    @commands.command(name='vedette')
    @commands.has_permissions(manage_guild=True)
    async def vedette_command(self, ctx, match_id: int = None):
        """[Admin] Change le match de la semaine. Sans ID : liste les matchs possibles."""
        events_cog = self.bot.get_cog('EventsCog')
        noms = events_cog.DISCORD_COMPETITIONS_NAMES if events_cog else ["Starligue"]
        debut, fin = self._semaine(datetime.now(pytz.timezone('Europe/Paris')).date())
        matchs = {m['id']: m for m in database.get_open_matches_between(debut, fin, noms)}
        if match_id is None:
            liste = "\n".join(f"`{i}` {'⭐ ' if m['vedette'] else ''}{m['equipe1']} vs {m['equipe2']}"
                              for i, m in matchs.items())
            return await ctx.send(liste or "Aucun match ouvert aux pronos cette semaine.")
        if match_id not in matchs:
            return await ctx.send("❌ Ce match n'est pas ouvert aux pronos cette semaine (`!vedette` pour la liste).")
        actuelle = database.get_vedette_between(debut, fin)
        # Retirer le doublé d'un match commencé changerait la règle après coup.
        if actuelle and actuelle['id'] not in matchs:
            return await ctx.send("❌ Le match de la semaine a déjà commencé, il ne peut plus changer.")
        await self._designer_vedette(matchs[match_id], debut, fin)

    async def _choisir_ecart(self, interaction, match_id, tranche):
        match = database.get_match_by_id(match_id)
        if not match or tranche not in database.TRANCHES_ECART:
            return await interaction.response.send_message("❌ Match introuvable.", ephemeral=True)
        debut = datetime.fromisoformat(match['date_match'])
        if debut.tzinfo is None:
            debut = debut.replace(tzinfo=timezone.utc)
        if match['pronos_fermes'] or datetime.now(timezone.utc) >= debut - timedelta(minutes=5):
            return await interaction.response.send_message(
                "⛔ Les pronostics sont fermés pour ce match.", ephemeral=True)
        database.save_ecart(interaction.user.id, match_id, tranche)
        prono = database.get_user_pronostic(interaction.user.id, match_id)
        if not prono:
            suite = "⚠️ Choisis aussi ton vainqueur avec une réaction, sinon l'écart ne compte pas."
        elif prono['pronostic'] == "N":
            suite = "⚠️ Tu as pronostiqué un nul : l'écart ne servira que si tu changes d'avis."
        else:
            gagnant = match['equipe1'] if prono['pronostic'] == "1" else match['equipe2']
            suite = f"Ton prono : **{gagnant}** de **{tranche}** buts."
        await interaction.response.send_message(f"📏 Écart **{tranche}** enregistré. {suite}", ephemeral=True)

    async def create_pronostic_messages_for_matches(self, matches):
        """Crée les messages de pronostics pour une liste de matchs."""
        channel = self.bot.get_channel(PRONO_CHANNEL_ID)
        if not channel:
            print(f"❌ (PRONOS) Canal de pronostics {PRONO_CHANNEL_ID} introuvable!")
            return
        
        for match in matches:
            if not database.get_prono_message(match['id']):
                await self.create_prono_message(channel, match)
                await asyncio.sleep(5)

    # on_raw_reaction_add et on_raw_reaction_remove restent INCHANGÉS

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
                    
        """Gère l'ajout de réactions pour les pronostics."""
        # Ignorer les réactions du bot
        if payload.user_id == self.bot.user.id:
            return
            
        # Vérifier si c'est dans le canal de pronostics
        if payload.channel_id != PRONO_CHANNEL_ID:
            return
                    
        # Si l'emoji n'est pas un emoji de pronostic, on le supprime
        if str(payload.emoji) not in PRONO_EMOJIS:
            try:
                channel = self.bot.get_channel(payload.channel_id)
                message = await channel.fetch_message(payload.message_id)
                # On vérifie que c'est bien un message de prono du bot avant de supprimer
                if message.author.id == self.bot.user.id and message.embeds:
                    await message.remove_reaction(payload.emoji, payload.member)
            except (discord.Forbidden, discord.NotFound):
                pass  
            return 
        
        # Récupérer le match associé au message
        with database.sqlite3.connect(database.DB_NAME) as con:
            con.row_factory = database.sqlite3.Row
            cur = con.cursor()
            cur.execute("""
                SELECT m.* FROM matchs m
                JOIN prono_messages pm ON m.id = pm.match_id
                WHERE pm.message_id = ?
            """, (payload.message_id,))
            match = cur.fetchone()
        
        if not match:
            return
            
        match_dict = {
            'id': match['id'],
            'pronos_fermes': match['pronos_fermes'],
            'date_match': datetime.fromisoformat(match['date_match'])
        }
        
        # Vérifier si les pronostics sont encore ouverts
        if match_dict['pronos_fermes']:
            channel = self.bot.get_channel(payload.channel_id)
            message = await channel.fetch_message(payload.message_id)
            await message.remove_reaction(payload.emoji, payload.member)
            return
        
        # Vérifier si on est à moins de 5 minutes du match
        now_utc = datetime.now(timezone.utc)
        if now_utc >= (match_dict['date_match'] - timedelta(minutes=5)):
            channel = self.bot.get_channel(payload.channel_id)
            message = await channel.fetch_message(payload.message_id)
            await message.remove_reaction(payload.emoji, payload.member)
            try:
                await payload.member.send("❌ Les pronostics sont fermés pour ce match (moins de 5 minutes avant le début).")
            except:
                pass
            return
        
        # Supprimer les autres réactions de l'utilisateur
        channel = self.bot.get_channel(payload.channel_id)
        message = await channel.fetch_message(payload.message_id)
        
        for emoji in PRONO_EMOJIS:
            if str(emoji) != str(payload.emoji):
                try:
                    await message.remove_reaction(emoji, payload.member)
                except:
                    pass
        
        # Enregistrer le pronostic
        pronostic_value = PRONO_MAPPING[str(payload.emoji)]
        database.save_or_update_pronostic(payload.user_id, match_dict['id'], pronostic_value)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload):
        """Gère la suppression de réactions (annulation de pronostic)."""
        # Ignorer les actions du bot
        if payload.user_id == self.bot.user.id:
            return
            
        # Vérifier si c'est dans le canal de pronostics
        if payload.channel_id != PRONO_CHANNEL_ID:
            return
            
        # Vérifier si c'est un emoji de pronostic
        if str(payload.emoji) not in PRONO_EMOJIS:
            return

        with database.sqlite3.connect(database.DB_NAME) as con:
            match = con.cursor().execute("""
                SELECT m.id, m.pronos_fermes, m.date_match FROM matchs m
                JOIN prono_messages pm ON m.id = pm.match_id
                WHERE pm.message_id = ?
            """, (payload.message_id,)).fetchone()
        if not match:
            return
        match_id, fermes, date_match = match
        # Prono fermé : la réaction retirée l'a été par le bot (réaction tardive
        # refusée) ou ne change plus rien — le prono enregistré reste.
        if fermes or datetime.now(timezone.utc) >= (
                datetime.fromisoformat(date_match) - timedelta(minutes=5)):
            return
        # Retirer sa réaction annule le prono. Conditionné à la valeur : quand le
        # joueur change d'avis, c'est le bot qui retire l'ANCIENNE réaction, et cet
        # événement ne doit pas effacer le nouveau choix.
        database.delete_pronostic(payload.user_id, match_id, PRONO_MAPPING[str(payload.emoji)])

    # check_pronos_closure reste INCHANGÉ
    
    @tasks.loop(minutes=1)
    async def check_pronos_closure(self):
        """Vérifie et ferme les pronostics 5 minutes avant chaque match."""
        now_utc = datetime.now(timezone.utc)
        limit_time = now_utc + timedelta(minutes=5)
        
        # Récupérer les matchs à fermer
        with database.sqlite3.connect(database.DB_NAME) as con:
            con.row_factory = database.sqlite3.Row
            cur = con.cursor()
            cur.execute("""
                SELECT m.*, pm.message_id, pm.channel_id 
                FROM matchs m
                JOIN prono_messages pm ON m.id = pm.match_id
                WHERE m.pronos_fermes = 0 
                AND m.date_match <= ?
            """, (limit_time,))
            matches_to_close = cur.fetchall()
        
        for match in matches_to_close:
            try:
                # Fermer les pronostics dans la DB
                database.close_match_pronostics(match['id'])
                
                # Mettre à jour le message Discord
                channel = self.bot.get_channel(match['channel_id'])
                if channel:
                    message = await channel.fetch_message(match['message_id'])
                    
                    # Modifier l'embed
                    embed = message.embeds[0]
                    embed.color = discord.Color.red()
                    embed.set_footer(text="⛔ Pronostics fermés")
                    
                    await message.edit(embed=embed, view=None)
                    
                print(f"✅ (PRONOS) Pronostics fermés pour {match['equipe1']} vs {match['equipe2']}")
                
            except Exception as e:
                print(f"❌ (PRONOS) Erreur fermeture pronostics match {match['id']}: {e}")


    # NOUVELLE TÂCHE pour le résumé hebdomadaire
    @tasks.loop(hours=1)
    async def publish_weekly_summary(self):
        """Vérifie chaque heure si on est lundi matin pour publier les classements."""
        now = datetime.now(pytz.timezone('Europe/Paris'))
        # On exécute le lundi à 10h du matin
        if now.weekday() == 0 and now.hour == 10:
            print("📅 (PRONOS) Lundi 10h, génération des classements...")
            await self.send_weekly_summary()

    async def send_weekly_summary(self):
        """Publie le bilan de la semaine passée. Renvoie le nombre de messages envoyés."""
        today = date.today()
        last_week_day = today - timedelta(days=7)
        start, end = database.get_week_dates(last_week_day)

        # Dernière chance pour les résultats manquants (match du dimanche soir,
        # ou boucle de résultats en échec) avant de figer le classement.
        events_cog = self.bot.get_cog('EventsCog')
        if events_cog:
            try:
                await events_cog._internal_check_and_process_results()
            except Exception as e:
                print(f"❌ (PRONOS) Récupération des résultats avant bilan : {e}")

        # Récupérer tous les matchs de la semaine
        all_matches = database.get_matches_in_date_range(start, end)

        if not all_matches:
            print("ℹ️ (PRONOS) Aucun match la semaine passée.")
            return 0

        sent = 0

        # Grouper par compétition
        matches_by_competition = {}
        for match in all_matches:
             # Si 'competition' n'est pas rempli (vieux matchs), on met "Inconnue" ou on essaye de deviner
            comp = match['competition'] if 'competition' in match.keys() and match['competition'] else "Compétition"
            if comp not in matches_by_competition:
                matches_by_competition[comp] = []
            matches_by_competition[comp].append(match)
        
        channel = self.bot.get_channel(ANNONCE_CHANNEL_ID)
        if not channel:
            print(f"❌ (PRONOS) Canal d'annonce {ANNONCE_CHANNEL_ID} introuvable.")
            return 0

        # POUR CHAQUE COMPÉTITION
        for competition_name, comp_matches in matches_by_competition.items():
            print(f"📊 (PRONOS) Traitement de la compétition : {competition_name}")
            
            # 1. Vérifier s'il y a eu de l'activité (des pronos)
            has_activity = False
            match_ids = [m['id'] for m in comp_matches]
            
            # On vérifie s'il y a au moins un prono sur un des matchs
            for match_id in match_ids:
                pronos = database.get_match_pronostics(match_id)
                if pronos:
                    has_activity = True
                    break
            
            if not has_activity:
                print(f"ℹ️ (PRONOS) Aucun pronostic pour {competition_name} cette semaine. Pas de message.")
                continue

            # 2. Préparer l'embed
            embed = discord.Embed(
                title=f"🏆 Bilan {competition_name} 🏆",
                description=f"Résumé des pronostics pour la semaine du {start.strftime('%d/%m')} au {end.strftime('%d/%m')}.",
                color=discord.Color.gold(),
                timestamp=datetime.now(timezone.utc)
            )

            # 3. Classement Hebdomadaire
            # On ne garde que les matchs terminés avec un résultat
            finished_matches_ids = [m['id'] for m in comp_matches if m['resultat']]
            # Matchs joués mais sans score : la récupération des résultats a échoué
            now_utc = datetime.now(timezone.utc)
            missing_results = []
            for m in comp_matches:
                if m['resultat']:
                    continue
                played_at = datetime.fromisoformat(m['date_match'])
                if played_at.tzinfo is None:
                    played_at = played_at.replace(tzinfo=timezone.utc)
                if played_at < now_utc:
                    missing_results.append(m)
            if missing_results:
                print(f"⚠️ (PRONOS) {competition_name} : {len(missing_results)} match(s) joué(s) sans résultat.")

            if not finished_matches_ids:
                value = "Aucun match terminé avec résultat cette semaine."
                if missing_results:
                    value = f"⏳ Résultats indisponibles pour {len(missing_results)} match(s), classement reporté."
                embed.add_field(
                    name="Classement de la Semaine",
                    value=value,
                    inline=False
                )
            else:
                weekly_leaderboard = database.get_leaderboard_for_matches(finished_matches_ids)
                weekly_text = "Aucun pronostic correct."
                if weekly_leaderboard:
                    weekly_text = ""
                    for rank, row in enumerate(weekly_leaderboard[:10], 1):
                        user = self.bot.get_user(row['user_id'])
                        name = user.display_name if user else f"Utilisateur {row['user_id']}"
                        emoji = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"**#{rank}**"
                        weekly_text += f"{emoji} **{name}** - {row['bons_pronos']}/{len(finished_matches_ids)} ({row['total_points']} pts)\n"
                
                embed.add_field(
                    name="🏆 Top 10 Semaine",
                    value=weekly_text,
                    inline=False
                )

            # 4. Classement Général de cette Compétition, SAISON EN COURS
            # (borne par defaut de get_general_leaderboard : les saisons passees
            # ne polluent plus le recap hebdomadaire.)
            general_leaderboard = database.get_general_leaderboard(POINTS_BON_PRONO, limit=10, competition=competition_name)
            
            general_text = "Aucun pronostic correct enregistré cette saison."
            if general_leaderboard:
                general_text = ""
                for rank, row in enumerate(general_leaderboard, 1):
                    user = self.bot.get_user(row['user_id'])
                    name = user.display_name if user else f"Utilisateur {row['user_id']}"
                    emoji = "👑" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"**#{rank}**"
                    general_text += f"{emoji} **{name}** - {row['total_points']} pts\n"

            embed.add_field(
                name="👑 Classement de la Saison",
                value=general_text,
                inline=False
            )
            
            embed.set_footer(text=f"Pronostics {competition_name}")
            await channel.send(embed=embed)
            print(f"✅ (PRONOS) Message envoyé pour {competition_name}.")
            sent += 1
            await asyncio.sleep(2)

        return sent

    @check_pronos_closure.before_loop
    @publish_weekly_summary.before_loop
    @vedette_loop.before_loop
    async def before_loops(self):
        """Attend que le bot soit prêt avant de démarrer les boucles."""
        await self.bot.wait_until_ready()

    def process_match_result(self, match_id, score_str):
        """Enregistre le résultat d'un match et règle les pronostics.

        Rejouable : appelé sur un match déjà réglé, il CORRIGE (reprend les points
        versés à tort, paie les nouveaux bons pronos) au lieu de payer deux fois.

        Retourne None si le score est illisible, sinon un dict :
        {"resultat": "1"|"N"|"2", "trouve": bool, "credites": n, "debites": n}.
        """
        resultat = database.resultat_from_score(score_str)
        if resultat is None:
            return None
        bilan = database.settle_match_result(match_id, resultat, score_str, POINTS_BON_PRONO,
                                             bonus_ecart=BONUS_ECART, series=SERIES)
        if bilan is None:
            return {"resultat": resultat, "trouve": False, "credites": 0, "debites": 0}
        return {"resultat": resultat, "trouve": True, **bilan}

    # NOUVELLES COMMANDES basées sur la semaine
    
    @commands.command(name='pronos')
    @commands.has_permissions(manage_guild=True)
    async def pronos_stats(self, ctx):
        """Commande admin pour voir les statistiques des pronostics de la semaine en cours."""
        start, end = database.get_week_dates(date.today())
        matchs = database.get_matches_in_date_range(start, end)
        
        if not matchs:
            await ctx.send("Aucun match programmé pour la semaine en cours.", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"📊 Statistiques - Semaine du {start.strftime('%d/%m')}",
            color=discord.Color.blue()
        )
        
        for match in matchs:
            pronos = database.get_match_pronostics(match['id'])
            pronos_count = {"1": 0, "N": 0, "2": 0}
            for _, prono in pronos:
                pronos_count[prono] += 1
            
            total = sum(pronos_count.values())
            
            # --- BLOC CORRIGÉ ---
            if total == 0:
                field_value = "Aucun pronostic pour ce match."
            else:
                # Calculer les pourcentages en amont pour plus de clarté
                p1 = (pronos_count['1'] / total) * 100
                pN = (pronos_count['N'] / total) * 100
                p2 = (pronos_count['2'] / total) * 100
                
                # Construire la chaîne de caractères complète
                field_value = (
                    f"Total: {total} pronostics\n"
                    f"{EMOJI_VICTOIRE_1} {match['equipe1']}: **{pronos_count['1']}** ({p1:.1f}%)\n"
                    f"{EMOJI_NUL} Nul: **{pronos_count['N']}** ({pN:.1f}%)\n"
                    f"{EMOJI_VICTOIRE_2} {match['equipe2']}: **{pronos_count['2']}** ({p2:.1f}%)"
                )
            
            embed.add_field(
                name=f"{match['equipe1']} vs {match['equipe2']}",
                value=field_value,
                inline=False
            )
        
        await ctx.send(embed=embed, ephemeral=True)

    @commands.command(name='bilan')
    @commands.has_permissions(manage_guild=True)
    async def bilan_command(self, ctx):
        """[Admin] Republie le bilan de la semaine passée (après récupération des résultats manquants)."""
        await ctx.send("🔄 Récupération des résultats et génération du bilan...", ephemeral=True)
        sent = await self.send_weekly_summary()
        if sent:
            await ctx.send(f"✅ Bilan publié ({sent} message(s)).", ephemeral=True)
        else:
            await ctx.send("ℹ️ Aucun bilan à publier pour la semaine passée.", ephemeral=True)

    @commands.command(name='classement')
    async def classement_command(self, ctx):
        """Affiche le classement provisoire de la semaine en cours."""
        start, end = database.get_week_dates(date.today())
        all_matches_this_week = database.get_matches_in_date_range(start, end)
        
        if not all_matches_this_week:
            await ctx.send("Aucun match programmé pour la semaine en cours.", ephemeral=True)
            return

        # --- CORRECTION APPLIQUÉE ICI ---
        # Filtrer uniquement les matchs qui ont un résultat en utilisant la bonne syntaxe
        finished_matches = [m for m in all_matches_this_week if m['resultat'] is not None]

        if not finished_matches:
            await ctx.send("Aucun match n'est encore terminé cette semaine pour établir un classement.", ephemeral=True)
            return

        # Utiliser uniquement les IDs des matchs terminés pour le classement
        match_ids = [m['id'] for m in finished_matches]
        leaderboard = database.get_leaderboard_for_matches(match_ids)
        
        if not leaderboard:
            await ctx.send("Aucun pronostic correct pour les matchs terminés de la semaine.", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"🏆 Classement Provisoire de la Semaine",
            description=f"Basé sur les matchs du {start.strftime('%d/%m')} au {end.strftime('%d/%m')}",
            color=discord.Color.gold(),
            timestamp=datetime.now(timezone.utc)
        )
        
        classement_text = ""
        for rank, row in enumerate(leaderboard[:10], 1):
            user_id, bons_pronos, total_points = row['user_id'], row['bons_pronos'], row['total_points']
            member = ctx.guild.get_member(user_id)
            member_name = member.display_name if member else f"Utilisateur Inconnu ({user_id})"
            
            emoji = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"**#{rank}**"
            # Correction : Utiliser la longueur de la liste des matchs terminés
            classement_text += f"{emoji} **{member_name}** - {bons_pronos}/{len(finished_matches)} ({total_points} pts)\n"
        
        embed.add_field(name="Top 10 Provisoire", value=classement_text, inline=False)
        await ctx.send(embed=embed)

    @commands.command(name='pendingmatches')
    @commands.has_permissions(manage_guild=True)
    async def pending_matches_command(self, ctx):
        """Affiche les matchs terminés qui n'ont pas encore de résultat enregistré."""
        # On regarde les matchs des 10 derniers jours pour ne pas surcharger
        since_date = datetime.now(timezone.utc) - timedelta(days=10)
        
        with database.sqlite3.connect(database.DB_NAME) as con:
            con.row_factory = database.sqlite3.Row
            cur = con.cursor()
            cur.execute("""
                SELECT id, equipe1, equipe2, date_match FROM matchs
                WHERE resultat IS NULL AND date_match >= ?
                ORDER BY date_match ASC
            """, (since_date.isoformat(),))
            matches_pending = cur.fetchall()

        if not matches_pending:
            await ctx.send("✅ Aucun match en attente de résultat dans les 10 derniers jours.", ephemeral=True)
            return

        description = "Voici les matchs dont le résultat n'a pas encore été traité. Utilisez `!setresult <ID> <score1>-<score2>`.\n\n"
        for match in matches_pending:
            match_time = datetime.fromisoformat(match['date_match']).astimezone(pytz.timezone('Europe/Paris'))
            description += f"**ID: {match['id']}** - {match['equipe1']} vs {match['equipe2']} _(le {match_time.strftime('%d/%m')})_\n"

        embed = discord.Embed(
            title="⏳ Matchs en Attente de Résultat",
            description=description,
            color=discord.Color.orange()
        )
        await ctx.send(embed=embed, ephemeral=True)

    @commands.command(name='setresult')
    @commands.has_permissions(manage_guild=True)
    async def set_result_command(self, ctx, match_id: int, score: str):
        """[Admin] Force le résultat d'un match et attribue les points."""
        try:
            # On réutilise la logique existante pour traiter le résultat !
            # C'est la meilleure façon de garantir la cohérence.
            bilan = self.process_match_result(match_id, score)

            if bilan is None:
                await ctx.send(f"❌ Le format du score `{score}` est invalide. Utilisez le format `25-23`.", ephemeral=True)
            elif not bilan["trouve"]:
                await ctx.send(f"❌ Aucun match avec l'ID `{match_id}` (voir `!pendingmatches`).", ephemeral=True)
            else:
                detail = f"{bilan['credites']} joueur(s) crédité(s)"
                if bilan["debites"]:
                    detail += (f", {bilan['debites']} joueur(s) débité(s) "
                               f"(points repris sur l'ancien résultat)")
                await ctx.send(f"✅ Résultat `{score}` enregistré pour le match ID `{match_id}` : {detail}.", ephemeral=True)
                # On peut maintenant lancer une vérification du classement
                await self.classement_command.callback(self, ctx)

        except Exception as e:
            await ctx.send(f"❌ Une erreur est survenue. L'ID de match `{match_id}` est-il correct ? Erreur: `{e}`", ephemeral=True)
            
    # --- COMMANDE CORRIGÉE ---
    @commands.command(name='userpronos')
    @commands.has_permissions(manage_guild=True)
    async def user_pronos_command(self, ctx, membre: discord.Member, *, portee: str = None):
        """[Admin] Affiche les pronostics corrects d'un utilisateur et les points gagnés.

        Saison en cours par défaut, comme `!cg`.
        `!userpronos @membre archive` remonte tout l'historique.
        """
        try:
            archive = (portee or "").strip().lower() in MOTS_CLES_ARCHIVE
            depuis = None if archive else database.DEBUT_SAISON_PRONOS
            correct_pronos = database.get_user_correct_pronostics(membre.id, depuis=depuis)
            
            if not correct_pronos:
                suffixe = "" if archive else " cette saison (`!userpronos @membre archive` pour tout l'historique)"
                await ctx.send(f"Cet utilisateur n'a aucun pronostic correct enregistré{suffixe}.", ephemeral=True)
                return
            
            # On calcule le total des points en se basant sur la constante
            total_points = sum(POINTS_BON_PRONO + p['bonus'] for p in correct_pronos)
            cadre = "toutes saisons" if archive else f"depuis le {_date_lisible(database.DEBUT_SAISON_PRONOS)}"
            
            embed = discord.Embed(
                title=f"✅ Pronostics Corrects pour {membre.display_name}",
                description=f"**Total :** {len(correct_pronos)} pronostics corrects / **{total_points}** points gagnés ({cadre}).",
                color=discord.Color.green()
            )
            
            description_text = ""
            # On limite l'affichage aux 15 plus récents pour éviter de dépasser les limites de Discord
            for prono in correct_pronos[:15]:
                match_time = datetime.fromisoformat(prono['date_match']).astimezone(pytz.timezone('Europe/Paris'))
                
                # Traduire le résultat en emoji pour la lisibilité
                result_emoji = "❓"
                if prono['resultat'] == '1': result_emoji = EMOJI_VICTOIRE_1
                elif prono['resultat'] == 'N': result_emoji = EMOJI_NUL
                elif prono['resultat'] == '2': result_emoji = EMOJI_VICTOIRE_2

                description_text += (
                    f"**{prono['equipe1']} vs {prono['equipe2']}** ({match_time.strftime('%d/%m')})\n"
                    # On affiche la constante de points au lieu de chercher dans la BDD
                    f"↳ Résultat: {result_emoji} | Points gagnés: **{POINTS_BON_PRONO + prono['bonus']}**\n"
                )
                
            embed.add_field(name="Détails des 15 derniers pronostics corrects", value=description_text, inline=False)
            
            await ctx.send(embed=embed, ephemeral=True)
            
        except Exception as e:
            await ctx.send(f"❌ Une erreur est survenue lors de la récupération des pronostics : `{e}`", ephemeral=True)

    @commands.command(name='repair_history')
    @commands.has_permissions(manage_guild=True)
    async def repair_history_command(self, ctx):
        """[Admin] Assigne 'Starligue' aux anciens matchs sans compétition."""
        try:
            # On appelle la fonction créée dans database.py
            count = database.fix_null_competitions("Starligue")
            
            if count > 0:
                await ctx.send(f"✅ Succès ! **{count}** anciens matchs ont été réassignés à la compétition 'Starligue'. Le classement devrait être restauré.", ephemeral=True)
            else:
                await ctx.send("ℹ️ Aucun match n'avait besoin d'être réparé (tous ont déjà une compétition).", ephemeral=True)
                
        except Exception as e:
            await ctx.send(f"❌ Erreur lors de la réparation : `{e}`", ephemeral=True)
    
    @commands.command(name='classementgeneral', aliases=['cg'])
    async def classement_general_command(self, ctx, *, argument: str = None):
        """
        Affiche un classement général de la SAISON EN COURS.

        Le classement repart de zéro à chaque saison, mais rien n'est effacé :
        les saisons passées restent lisibles avec le mot-clé `archive`.

        Usage :
        !cg                    -> classement GLOBAL de la saison (toutes compétitions)
        !cg Starligue          -> uniquement la Starligue, saison en cours
        !cg Euro               -> uniquement l'Euro, saison en cours
        !cg archive            -> tout l'historique, saisons passées comprises
        !cg archive Starligue  -> tout l'historique, Starligue seulement

        Tous les joueurs classés sont listés, dix par page. Tout le
        monde peut lancer la commande et tourner les pages ; les flèches
        n'expirent jamais.
        """
        # Suppression du message de commande pour garder le chat propre
        try:
            await ctx.message.delete()
        except:
            pass

        # `archive` en premier mot bascule sur tout l'historique ; le reste de la
        # ligne, s'il y en a un, reste le filtre de compétition.
        mots = (argument or "").strip().split(maxsplit=1)
        archive = bool(mots) and mots[0].lower() in MOTS_CLES_ARCHIVE
        if archive:
            competition = mots[1].strip() if len(mots) > 1 else None
        else:
            competition = (argument or "").strip() or None

        try:
            resultat = self._cg_page(ctx.guild, 0, archive, competition)

            if not resultat:
                if competition:
                    msg = f"Aucun pronostic correct sur **{competition.capitalize()}**. Vérifiez l'orthographe."
                elif archive:
                    msg = "Aucun pronostic correct enregistré, toutes saisons confondues."
                else:
                    msg = "Aucun pronostic correct pour l'instant cette saison. `!cg archive` pour les saisons passées."
                await ctx.send(f"❌ {msg}", delete_after=10)
                return

            # Envoi du classement
            embed, view = resultat
            await ctx.send(embed=embed, view=view)

        except Exception as e:
            print(f"Erreur classement: {e}")
            await ctx.send("❌ Une erreur est survenue lors de la génération du classement.", delete_after=5)

    @app_commands.command(name='classement_pronos', description="Le classement des pronostiqueurs et ta série en cours.")
    @app_commands.describe(competition="Une seule compétition (défaut : toutes)")
    @app_commands.choices(competition=[app_commands.Choice(name=c, value=c)
                                       for c in ("Starligue", "Mondial Masculin")])
    async def classement_pronos(self, interaction: discord.Interaction, competition: str = None):
        lignes = database.get_general_leaderboard(POINTS_BON_PRONO, limit=None, competition=competition)
        moi = interaction.user.id
        rang = next((i for i, r in enumerate(lignes, 1) if r['user_id'] == moi), None)
        serie = database.get_serie(moi)
        prochain = min((n for n in SERIES if n > serie), default=None)
        perso = f"Ta place : **#{rang}** sur {len(lignes)}" if rang else "Tu n'es pas encore classé"
        perso += f"\n🔥 Série en cours : **{serie}**"
        if prochain:
            perso += f" (à {prochain} : +{SERIES[prochain]} pts)"
        page = self._cg_page(interaction.guild, 0, False, competition)
        if not page:
            return await interaction.response.send_message(
                f"Aucun bon pronostic pour l'instant.\n{perso}", ephemeral=True)
        embed, view = page
        embed.add_field(name="Toi", value=perso, inline=False)
        options = {"view": view} if view else {}
        await interaction.response.send_message(embed=embed, ephemeral=True, **options)

    def _cg_page(self, guild, page, archive, competition):
        """Construit (embed, view) pour une page du classement général, ou None s'il
        n'y a personne à classer.

        La base est relue à chaque appel : un message posté il y a un mois affiche,
        dès qu'on tourne une page, le classement du jour et non une photo figée.
        """
        depuis = None if archive else database.DEBUT_SAISON_PRONOS
        leaderboard = database.get_general_leaderboard(
            POINTS_BON_PRONO, limit=None, competition=competition, depuis=depuis
        )
        if not leaderboard:
            return None

        nb_pages = (len(leaderboard) + CG_PAR_PAGE - 1) // CG_PAR_PAGE
        # Le classement a pu raccourcir depuis que la flèche cliquée a été posée.
        page = max(0, min(page, nb_pages - 1))
        debut = page * CG_PAR_PAGE
        lignes = leaderboard[debut:debut + CG_PAR_PAGE]

        if archive:
            portee = "Toutes saisons confondues (archive)."
        else:
            portee = f"Saison en cours, depuis le {_date_lisible(database.DEBUT_SAISON_PRONOS)}."

        # Configuration du titre et de la description
        if competition:
            titre = f"🏆 Classement Général : {competition.capitalize()}"
            desc = f"Les meilleurs pronostiqueurs sur la **{competition.capitalize()}**."
            couleur = discord.Color.blue()
        else:
            titre = "👑 Classement Général (Global)"
            desc = "Toutes compétitions confondues (Starligue + Euro + ...)."
            couleur = discord.Color.gold()
        if archive:
            titre += " — archive"

        embed = discord.Embed(
            title=titre,
            description=f"{desc}\n*{portee}*",
            color=couleur,
            timestamp=datetime.now(timezone.utc)
        )

        classement_text = ""
        for rank, row in enumerate(lignes, debut + 1):
            user_id, bons_pronos, total_points = row['user_id'], row['bons_pronos'], row['total_points']
            member = guild.get_member(user_id) if guild else None
            member_name = member.display_name if member else f"Utilisateur ({user_id})"

            # Médailles
            if rank == 1: emoji = "🥇"
            elif rank == 2: emoji = "🥈"
            elif rank == 3: emoji = "🥉"
            else: emoji = f"**#{rank}**"

            classement_text += f"{emoji} **{member_name}** - **{total_points}** pts ({bons_pronos} bons)\n"

        if nb_pages == 1:
            nom_champ = "Top Joueurs"
        else:
            nom_champ = f"Places {debut + 1} à {debut + len(lignes)} sur {len(leaderboard)}"
        embed.add_field(name=nom_champ, value=classement_text, inline=False)

        return embed, _cg_view(page, nb_pages, archive, competition)

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        """Boutons d'écart et flèches du classement : ouverts à tous, sans expiration."""
        if interaction.type != discord.InteractionType.component:
            return
        custom_id = (interaction.data or {}).get('custom_id', '')
        if custom_id.startswith(ECART_CUSTOM_ID + ":"):
            match_id, tranche = custom_id[len(ECART_CUSTOM_ID) + 1:].split(":", 1)
            return await self._choisir_ecart(interaction, int(match_id), tranche)
        etat = _cg_lire_custom_id(custom_id)
        if etat is None:
            return

        resultat = self._cg_page(interaction.guild, *etat)
        if resultat is None:
            # Un classement « saison en cours » posté la saison passée, relu après
            # le déplacement de DEBUT_SAISON_PRONOS : il n'y a plus rien à paginer.
            await interaction.response.send_message(
                "Aucun pronostic correct pour l'instant cette saison : le classement est reparti de zéro.",
                ephemeral=True)
            return

        embed, view = resultat
        await interaction.response.edit_message(embed=embed, view=view)

async def setup(bot):
    await bot.add_cog(PronosticsCog(bot))
