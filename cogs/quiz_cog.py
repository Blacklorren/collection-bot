"""
Quiz « Qui suis-je ? » : un joueur à deviner chaque jour dans le salon.

Un indice tombe toutes les QUIZ_INTERVALLE_MIN minutes, du plus vague au plus
évident. Le premier qui écrit le nom dans le salon gagne QUIZ_PACKS pack(s).

La partie vit en base (`quiz_parties`) : un redémarrage reprend au bon indice, et ne
relance jamais le quiz du jour.

Réglages (.env) :
  QUIZ_CHANNEL_ID      salon du quiz (défaut : celui des gros tirages) ; 0 = désactivé.
                       Les membres doivent pouvoir y ÉCRIRE, c'est là qu'ils répondent.
  QUIZ_HEURE           heure de Paris du premier indice (défaut 20)
  QUIZ_INTERVALLE_MIN  minutes entre deux indices (défaut 10)
  QUIZ_PACKS           packs du gagnant (défaut 1)
"""
import os
from datetime import datetime, timedelta, timezone

import discord
import pytz
from discord.ext import commands, tasks

import database
from cogs.collection_cog import ANNONCE_CHANNEL_ID
from utils import quiz

PARIS = pytz.timezone("Europe/Paris")
QUIZ_CHANNEL_ID = int(os.getenv("QUIZ_CHANNEL_ID", str(ANNONCE_CHANNEL_ID)) or 0)
QUIZ_HEURE = int(os.getenv("QUIZ_HEURE", "20"))
QUIZ_INTERVALLE_MIN = int(os.getenv("QUIZ_INTERVALLE_MIN", "10"))
QUIZ_PACKS = int(os.getenv("QUIZ_PACKS", "1"))
# Bot rallumé tard : passé ce délai on saute le jour plutôt que de jouer à minuit.
QUIZ_RETARD_MAX_H = 3


class QuizCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.joueurs = quiz.charger()
        # Partie en cours gardée en mémoire : on_message passe sur CHAQUE message du
        # serveur, il ne doit pas ouvrir la base à chaque fois.
        self.partie = None

    async def cog_load(self):
        partie = database.quiz_en_cours()
        self.partie = dict(partie) if partie else None
        self.quiz_loop.start()

    async def cog_unload(self):
        self.quiz_loop.cancel()

    # --- Déroulé ---

    @tasks.loop(minutes=1)
    async def quiz_loop(self):
        # Une exception non rattrapée arrêterait la boucle pour de bon.
        try:
            await self._tick(datetime.now(timezone.utc))
        except Exception as e:
            print(f"❌ (QUIZ) {type(e).__name__} : {e}")

    @quiz_loop.before_loop
    async def before_quiz_loop(self):
        await self.bot.wait_until_ready()

    async def _tick(self, maintenant):
        if self.partie:
            if maintenant >= datetime.fromisoformat(self.partie["prochain_indice"]):
                await self._avancer(maintenant)
            return
        local = maintenant.astimezone(PARIS)
        jour = local.date().isoformat()
        if (QUIZ_CHANNEL_ID and QUIZ_HEURE <= local.hour < QUIZ_HEURE + QUIZ_RETARD_MAX_H
                and not database.quiz_du_jour_joue(jour)):
            await self._lancer(self.bot.get_channel(QUIZ_CHANNEL_ID), maintenant, jour)

    async def _lancer(self, salon, maintenant, jour):
        """Pose un nouveau joueur. Renvoie False si le salon est inaccessible."""
        if salon is None:
            print(f"❌ (QUIZ) Salon {QUIZ_CHANNEL_ID} introuvable (QUIZ_CHANNEL_ID)")
            return False
        joueur = quiz.choisir(self.joueurs, database.quiz_historique())
        # L'envoi d'abord : si Discord refuse, aucun quiz fantôme ne reste ouvert.
        await salon.send(embed=self._embed(joueur, 1))
        prochain = (maintenant + timedelta(minutes=QUIZ_INTERVALLE_MIN)).isoformat()
        pid = database.quiz_creer(joueur["id"], salon.id, prochain, jour)
        self.partie = {"id": pid, "joueur_id": joueur["id"], "channel_id": salon.id,
                       "indices": 1, "prochain_indice": prochain}
        return True

    async def _avancer(self, maintenant):
        """Indice suivant, ou fin sans gagnant quand il n'y en a plus."""
        partie = self.partie
        joueur = self.joueurs.get(partie["joueur_id"])
        salon = self.bot.get_channel(partie["channel_id"])
        if joueur is None or salon is None:      # joueur retiré des données, salon supprimé
            database.quiz_clore(partie["id"])
            self.partie = None
            return
        if partie["indices"] >= len(quiz.indices(joueur)):
            self.partie = None
            if database.quiz_clore(partie["id"]):
                await self._reveler(salon, joueur, "⌛ Personne n'a trouvé !",
                                    f"C'était **{joueur['nom']}**. On se retrouve au prochain quiz.")
            return
        partie["indices"] += 1
        partie["prochain_indice"] = (maintenant + timedelta(minutes=QUIZ_INTERVALLE_MIN)).isoformat()
        database.quiz_avancer(partie["id"], partie["indices"], partie["prochain_indice"])
        await salon.send(embed=self._embed(joueur, partie["indices"]))

    def _embed(self, joueur, nombre):
        tous = quiz.indices(joueur)
        lignes = [f"**{i}.** {texte}" for i, texte in enumerate(tous[:nombre], 1)]
        e = discord.Embed(title="🕵️ Qui suis-je ?", description="\n".join(lignes),
                          color=discord.Color.teal())
        suite = (f"Prochain indice dans {QUIZ_INTERVALLE_MIN} min" if nombre < len(tous)
                 else f"Dernier indice ! Fin dans {QUIZ_INTERVALLE_MIN} min")
        s = "s" if QUIZ_PACKS > 1 else ""
        e.set_footer(text=f"Indice {nombre}/{len(tous)} · {suite} · "
                          f"Écris le nom ici : le premier gagne {QUIZ_PACKS} pack{s}")
        return e

    async def _reveler(self, salon, joueur, titre, texte):
        e = discord.Embed(title=titre, description=texte, color=discord.Color.gold())
        if joueur.get("source"):
            e.add_field(name="Source", value=f"[Sa fiche Wikipédia]({joueur['source']})")
        fichier = None
        collection = self.bot.get_cog("CollectionCog")
        carte = collection.card_map.get(joueur["carte"]) if collection and joueur["carte"] else None
        if carte:
            fichier, url = await collection._card_image(carte)
            e.set_image(url=url)
        if fichier:
            await salon.send(embed=e, file=fichier)
        else:
            await salon.send(embed=e)

    # --- Réponses ---

    @commands.Cog.listener()
    async def on_message(self, message):
        partie = self.partie
        if (partie is None or message.author.bot or message.channel.id != partie["channel_id"]
                or message.content.startswith(("!", "/"))):
            return
        joueur = self.joueurs.get(partie["joueur_id"])
        if joueur is None or not quiz.bonne_reponse(message.content, joueur):
            return
        # Deux bonnes réponses à la même seconde : la base tranche.
        if not database.quiz_gagner(partie["id"], message.author.id, QUIZ_PACKS):
            return
        self.partie = None
        s = "s" if QUIZ_PACKS > 1 else ""
        n = partie["indices"]
        await self._reveler(
            salon=message.channel, joueur=joueur, titre="🎉 Trouvé !",
            texte=f"{message.author.mention} a reconnu **{joueur['nom']}** en {n} indice"
                  f"{'s' if n > 1 else ''} et gagne **{QUIZ_PACKS} pack{s}** (`/ouvrir`).")


async def setup(bot):
    await bot.add_cog(QuizCog(bot))
