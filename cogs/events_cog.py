import discord
from discord.ext import commands, tasks
import feedparser
import asyncio
import os
from datetime import datetime, timezone, timedelta, date
import re
import pytz
import database
import aiohttp
import json
import html as html_lib
from urllib.parse import quote
from bs4 import BeautifulSoup
from utils import livescore

# --- CORRECTION : Variable remise pour éviter l'erreur dans test_cog ---
LIVESCORE_URL = "https://www.livescore.in/fr/handball/france/starligue/"

# --- Configuration ---
RSS_URL = "https://handnews.fr/feed"
CHANNEL_ID = int(os.getenv('CHANNEL_ID')) if os.getenv('CHANNEL_ID') else None
CHECK_INTERVAL = 1800

# --- Rendu des articles Handnews ---
# ⚠️ https://handnews.fr/favicon.ico renvoie un 404 (et Discord ne rend pas les .ico)
HANDNEWS_ICON = "https://handnews.fr/wp-content/themes/handnews/assets/img/favicon/favicon_handnews_144.png"
HANDNEWS_COLOR = 0xE8874F
RSS_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; CollectionBot/1.0)"}
RSS_DESC_MAX = 400
MAX_SEEN_ARTICLES = 500  # borne la mémoire du set seen_articles


# --- Helpers RSS ---
def clean_html_text(raw: str) -> str:
    """Nettoie un champ RSS WordPress : entités doublement encodées (&#8217;),
    balises résiduelles, espaces insécables et '[…]' de fin."""
    if not raw:
        return ""
    text = raw
    # WordPress encode deux fois : &amp;#8217; -> &#8217; -> ’
    for _ in range(2):
        new = html_lib.unescape(text)
        if new == text:
            break
        text = new
    text = BeautifulSoup(text, "html.parser").get_text(" ")
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s*\[\s*(?:…|\.\.\.)\s*\]\s*$", "…", text)
    return text


def safe_url(url: str) -> str | None:
    """Percent-encode les caractères non-ASCII des URLs d'images
    (ex: '©AurelieNOTAR-2497.jpg') que Discord refuse parfois."""
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    if not url.startswith(("http://", "https://")):
        return None
    return quote(url, safe=":/?#[]@!$&'()*+,;=%~")


def extract_article_image(entry) -> str | None:
    """Image en pleine résolution : content:encoded contient le 900px,
    media:content seulement la vignette 300x200."""
    for content in entry.get("content", []) or []:
        soup = BeautifulSoup(content.get("value", ""), "html.parser")
        img = soup.find("img")
        if img and img.get("src"):
            return safe_url(img["src"])
    for media in entry.get("media_content", []) or []:
        url = media.get("url")
        if url:
            # -300x200.jpg -> .jpg
            return safe_url(re.sub(r"-\d+x\d+(?=\.(?:jpg|jpeg|png|webp)$)", "", url))
    return None


def entry_datetime(entry):
    """Date réelle de publication de l'article (pas l'heure du check du bot)."""
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed:
        return datetime(*parsed[:6], tzinfo=timezone.utc)
    return datetime.now(timezone.utc)

# --- CONFIGURATION SLACK ---
SLACK_WEBHOOK_URL = os.getenv('SLACK_WEBHOOK_URL')

# --- FRÉQUENCES ---
MATCH_CHECK_INTERVAL = 86400 # 24 heures
RESULTS_CHECK_INTERVAL = 7200 # 2 heures

# --- Browserless ---
BROWSERLESS_API_TOKEN = os.getenv('BROWSERLESS_API_TOKEN')
BROWSERLESS_CONTENT_API_URL = f"https://production-sfo.browserless.io/content?token={BROWSERLESS_API_TOKEN}"

# livescore.in affiche les horaires dans le fuseau du navigateur de scraping,
# que l'API REST de Browserless ne permet pas de fixer. Une sonde injectée dans
# la page le remonte ; ce réglage n'est que le repli si elle n'a pas tourné.
LIVESCORE_SOURCE_TZ_NAME = os.getenv('LIVESCORE_SOURCE_TZ', 'UTC')
try:
    LIVESCORE_SOURCE_TZ = pytz.timezone(LIVESCORE_SOURCE_TZ_NAME)
except Exception:
    print(f"⚠️ LIVESCORE_SOURCE_TZ invalide ('{LIVESCORE_SOURCE_TZ_NAME}'), repli sur UTC")
    LIVESCORE_SOURCE_TZ_NAME = 'UTC'
    LIVESCORE_SOURCE_TZ = pytz.utc


# --- Alertes de casse du scraping ---
# Salon où signaler une casse : BOT_ALERT_CHANNEL_ID s'il est défini, sinon le
# salon texte nommé BOT_ALERT_CHANNEL_NAME (« bot ») de la guild.
BOT_ALERT_CHANNEL_ID = int(os.getenv('BOT_ALERT_CHANNEL_ID')) if os.getenv('BOT_ALERT_CHANNEL_ID') else None
BOT_ALERT_CHANNEL_NAME = os.getenv('BOT_ALERT_CHANNEL_NAME', 'bot')
# Une même panne (mêmes compétitions, même type d'erreur) n'est re-signalée
# qu'après ce délai : la boucle des résultats tourne toutes les 2 h le soir.
ALERT_REPEAT_AFTER = timedelta(hours=6)


class EventsCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.seen_articles = set()
        self.first_check = True
        self._scrape_issues = []       # [(compétition, message)] du passage en cours
        self._last_fetch_error = None  # dernière erreur HTTP Browserless
        self._last_alerts = {}         # signature -> date du dernier envoi
        
        # 1. LISTE COMPLÈTE
        self.COMPETITIONS = [
            {"name": "Starligue", "url": "https://www.livescore.in/fr/handball/france/starligue/fixtures/"},
            {"name": "Euro", "url": "https://www.livescore.in/fr/handball/europe/ehf-euro/fixtures/"},
            {"name": "LFH", "url": "https://www.livescore.in/fr/handball/france/division-1-femmes/fixtures/"},
            {"name": "Euro Féminin", "url": "https://www.livescore.in/fr/handball/europe/ehf-euro-women/fixtures/", "teams_filter": ["france"]},
            {"name": "Mondial Masculin", "url": "https://www.livescore.in/fr/handball/monde/championnat-du-monde/fixtures/", "teams_filter": ["france"]},
            {"name": "Mondial Féminin", "url": "https://www.livescore.in/fr/handball/monde/championnat-du-monde-femmes/fixtures/", "teams_filter": ["france"]},
            {"name": "Ligue des Champions Masculine", "url": "https://www.livescore.in/fr/handball/europe/ligue-des-champions/fixtures/", "teams_filter": ["paris", "psg","nantes"]},
            {"name": "Ligue des Champions Féminine", "url": "https://www.livescore.in/fr/handball/europe/ligue-des-champions-femmes/fixtures/", "teams_filter": ["metz", "brest-bretagne"]},
            {"name": "Ligue Européene Masculine", "url": "https://www.livescore.in/fr/handball/europe/ligue-europeenne/fixtures/", "teams_filter": ["montpellier"]},
            {"name": "Ligue Européenne Féminine", "url": "https://www.livescore.in/fr/handball/europe/ligue-europeenne-femmes/fixtures/", "teams_filter": ["chambray-touraine", "dijon"]}
        ]
        
        # 2. FILTRE DISCORD
        # Compétitions qui ont un événement Discord ET des pronos. Le Mondial est
        # limité aux matchs de la France par son `teams_filter` ci-dessus : il prend
        # le relais pendant la trêve de Starligue.
        self.DISCORD_COMPETITIONS_NAMES = ["Starligue", "Mondial Masculin"]
        
        if not BROWSERLESS_API_TOKEN: print("❌ Token Browserless manquant")
        if not SLACK_WEBHOOK_URL: print("⚠️ Webhook Slack manquant")

        self.check_rss_loop.start()
        self.check_matches_loop.start()
        self.check_results_loop.start()
        
    def cog_unload(self):
        self.check_rss_loop.cancel()
        self.check_matches_loop.cancel()
        self.check_results_loop.cancel()

    # --- RSS ---
    @tasks.loop(seconds=CHECK_INTERVAL)
    async def check_rss_loop(self):
        if CHANNEL_ID is None: return
        channel = self.bot.get_channel(CHANNEL_ID)
        if not channel:
            print("❌ (RSS) Salon introuvable")
            return
        try:
            timeout = aiohttp.ClientTimeout(total=30)
            async with aiohttp.ClientSession(timeout=timeout, headers=RSS_HEADERS) as session:
                async with session.get(RSS_URL) as response:
                    if response.status != 200:
                        print(f"❌ (RSS) HTTP {response.status}")
                        return
                    # .read() : on laisse feedparser gérer l'encodage déclaré dans le XML
                    content = await response.read()

            feed = feedparser.parse(content)

            # On ne bloque PAS sur feed.bozo : il passe à True pour des broutilles
            # (namespace inconnu, BOM...) alors que les entrées restent exploitables.
            if not feed.entries:
                print(f"⚠️ (RSS) Aucune entrée (bozo={feed.bozo} {feed.get('bozo_exception')})")
                return

            nouveaux = 0
            for entry in reversed(feed.entries):
                link = entry.get('link')
                if not link or link in self.seen_articles:
                    continue
                self.seen_articles.add(link)
                if not self.first_check:
                    await self.send_article_to_discord(channel, entry)
                    nouveaux += 1
                    await asyncio.sleep(1)  # évite le rate-limit Discord

            if len(self.seen_articles) > MAX_SEEN_ARTICLES:
                self.seen_articles = set(list(self.seen_articles)[-MAX_SEEN_ARTICLES:])

            if self.first_check:
                self.first_check = False
                print(f"✅ (RSS) Amorçage : {len(self.seen_articles)} articles marqués comme vus")
            elif nouveaux:
                print(f"📰 (RSS) {nouveaux} nouvel(s) article(s) publié(s)")

        except asyncio.TimeoutError:
            print("❌ (RSS) Timeout sur handnews.fr")
        except Exception as e:
            print(f"❌ (RSS) Erreur : {type(e).__name__} : {e}")

    async def send_article_to_discord(self, channel, entry):
        try:
            titre = clean_html_text(entry.get('title', 'Sans titre'))

            embed = discord.Embed(
                title=titre[:256],
                url=entry.get('link'),
                color=HANDNEWS_COLOR,
                timestamp=entry_datetime(entry)
            )

            resume = clean_html_text(entry.get('summary', ''))
            if resume:
                if len(resume) > RSS_DESC_MAX:
                    resume = resume[:RSS_DESC_MAX].rsplit(' ', 1)[0] + "…"
                embed.description = resume

            image = extract_article_image(entry)
            if image:
                embed.set_image(url=image)

            embed.set_author(
                name="Handnews.fr",
                url="https://handnews.fr",
                icon_url=HANDNEWS_ICON
            )

            # Auteur + catégories de l'article en pied d'embed
            tags = [clean_html_text(t.get('term', '')) for t in (entry.get('tags') or [])]
            tags = [t for t in tags if t][:3]
            auteur = clean_html_text(entry.get('author', ''))
            pied = " • ".join(p for p in (auteur, " · ".join(tags)) if p)
            embed.set_footer(text=(pied[:2048] or "Handnews.fr"))

            await channel.send(embed=embed)

        except discord.HTTPException as e:
            print(f"❌ (RSS) Discord a refusé l'embed : {e}")
        except Exception as e:
            print(f"❌ (RSS) Envoi impossible : {type(e).__name__} : {e}")

    # --- ALERTES ---

    def _report_scrape_issue(self, competition_name, message, kind=None, bucket=None):
        """Note une casse du scraping, envoyée en un seul message en fin de passage.

        `kind` résume le type de panne (sans détail variable) : c'est lui qui
        sert à ne pas renvoyer la même alerte à chaque passage. `bucket` sépare
        la boucle des résultats de celle des matchs, qui peuvent se chevaucher.
        """
        target = self._scrape_issues if bucket is None else bucket
        target.append((competition_name, message, kind or message))

    def _find_alert_channel(self):
        if BOT_ALERT_CHANNEL_ID:
            channel = self.bot.get_channel(BOT_ALERT_CHANNEL_ID)
            if channel:
                return channel
        guild = self.bot.get_guild(self.bot.guild_id)
        if guild:
            return discord.utils.get(guild.text_channels, name=BOT_ALERT_CHANNEL_NAME)
        return None

    async def _flush_scrape_alert(self, title, issues=None):
        """Poste les casses accumulées dans #bot (une fois par panne et par 6 h)."""
        if issues is None:
            issues, self._scrape_issues = self._scrape_issues, []
        if not issues:
            return

        signature = (title, tuple(sorted({(comp, kind) for comp, _, kind in issues})))
        now = datetime.now(timezone.utc)
        last = self._last_alerts.get(signature)
        if last and now - last < ALERT_REPEAT_AFTER:
            print(f"🔕 (ALERTE) {title} : déjà signalé à {last:%H:%M} UTC, pas de nouveau message")
            return

        channel = self._find_alert_channel()
        if channel is None:
            print(f"❌ (ALERTE) Salon d'alerte introuvable (BOT_ALERT_CHANNEL_ID / #{BOT_ALERT_CHANNEL_NAME})")
            return

        lines = [f"**{comp}** — {message}" for comp, message, _ in issues]
        description = "\n".join(lines)
        if len(description) > 3900:
            description = description[:3900] + "\n…"
        embed = discord.Embed(
            title=f"⚠️ {title}",
            description=description,
            color=discord.Color.red(),
            timestamp=now,
        )
        embed.set_footer(text="Détails complets dans les logs du bot")
        try:
            await channel.send(embed=embed)
            self._last_alerts[signature] = now
            print(f"🚨 (ALERTE) {len(issues)} problème(s) signalé(s) dans #{channel.name}")
        except Exception as e:
            print(f"❌ (ALERTE) Envoi impossible : {type(e).__name__} : {e}")

    # --- SCRAPING ---

    async def _fetch_rendered_html(self, url, competition_name, with_tz_probe=True):
        """HTML rendu par Browserless, ou None si l'appel échoue.

        La sonde de fuseau est injectée via `addScriptTag` : si l'API la refuse,
        l'appelant retente sans plutôt que de perdre tout le scraping.
        """
        payload = {
            "url": url,
            "gotoOptions": {"waitUntil": "networkidle2", "timeout": 30000},
            "waitForSelector": {"selector": ".event__match", "timeout": 15000},
            "bestAttempt": True,
        }
        if with_tz_probe:
            payload["addScriptTag"] = [{"content": livescore.TZ_PROBE_SCRIPT}]

        suffix = "" if with_tz_probe else " (sans sonde fuseau)"
        async with aiohttp.ClientSession() as session:
            async with session.post(BROWSERLESS_CONTENT_API_URL, json=payload, timeout=45) as response:
                print(f"📡 (SCRAPING) [{competition_name}] Réponse Browserless{suffix}: {response.status}")
                if response.status != 200:
                    body = (await response.text())[:200]
                    print(f"❌ (SCRAPING) [{competition_name}] Erreur HTTP {response.status} : {body}")
                    self._last_fetch_error = f"HTTP {response.status} : {body[:120]}"
                    return None
                return await response.text()

    async def scrape_livescore_matches(self, url, competition_name, teams_filter=None):
        if not BROWSERLESS_API_TOKEN:
            print(f"❌ (SCRAPING) [{competition_name}] Token Browserless manquant")
            self._report_scrape_issue(competition_name, "token Browserless manquant (`BROWSERLESS_API_TOKEN`)")
            return []

        print(f"🔍 (SCRAPING) [{competition_name}] Démarrage du scraping : {url}")
        matches = []
        paris_tz = pytz.timezone('Europe/Paris')

        try:
            self._last_fetch_error = None
            html = await self._fetch_rendered_html(url, competition_name)
            if html is None:
                html = await self._fetch_rendered_html(url, competition_name, with_tz_probe=False)
            if html is None:
                error = self._last_fetch_error or "réponse vide"
                self._report_scrape_issue(
                    competition_name, f"Browserless en échec : {error}",
                    kind=f"browserless {error.split(' :')[0]}",
                )
                return matches
            print(f"📄 (SCRAPING) [{competition_name}] HTML reçu: {len(html)} caractères")

            if not livescore.has_initial_feeds(html):
                # Pas une page livescore normale : blocage, captcha, page d'erreur…
                print(f"❌ (SCRAPING) [{competition_name}] Page inattendue (aucun flux de données)")
                self._report_scrape_issue(
                    competition_name,
                    f"page inattendue (aucun flux de données, {len(html)} caractères) : blocage ou refonte du site ?",
                    kind="page inattendue",
                )
                return matches

            soup = BeautifulSoup(html, 'html.parser')
            now_paris = datetime.now(paris_tz)
            now_utc = datetime.now(timezone.utc)
            limit_date_utc = now_utc + timedelta(days=7)

            source_tz, tz_label = livescore.detect_source_timezone(soup)
            if source_tz is None:
                source_tz, tz_label = LIVESCORE_SOURCE_TZ, f"{LIVESCORE_SOURCE_TZ_NAME} (repli, sonde absente)"
            print(f"🕒 (SCRAPING) [{competition_name}] Horaires de la page lus en {tz_label}")

            feed_times = livescore.extract_feed_start_times(html)
            containers, selector = livescore.find_match_rows(soup)
            print(f"📦 (SCRAPING) [{competition_name}] Conteneurs trouvés: {len(containers)} ({selector}), horaires dans le flux: {len(feed_times)}")
            if not containers:
                print(f"📝 (SCRAPING) [{competition_name}] Extrait page: {soup.get_text(' ', strip=True)[:300]}...")
                announced = livescore.count_feed_fixtures(html)
                if announced:
                    # Le flux annonce des matchs mais aucune ligne n'est trouvée :
                    # les sélecteurs de lignes ne correspondent plus au DOM.
                    self._report_scrape_issue(
                        competition_name,
                        f"aucune ligne de match trouvée alors que le flux en annonce {announced} : sélecteurs à revoir",
                        kind="0 ligne",
                    )
                return matches
            if not feed_times:
                self._report_scrape_issue(
                    competition_name,
                    "flux d'horaires introuvable, repli sur l'affichage (les matchs hors écran seront perdus)",
                    kind="flux absent",
                )

            skipped = []
            for idx, container in enumerate(containers):
                row = livescore.parse_match_row(container, now_paris.date(), feed_times)
                if "error" in row:
                    skipped.append(f"#{idx} {row['error']}")
                    continue

                team1, team2 = row["team1"], row["team2"]
                if teams_filter and not any(
                    f.lower() in team1.lower() or f.lower() in team2.lower() for f in teams_filter
                ):
                    continue

                if row["start_utc"] is not None:
                    start_time_utc = row["start_utc"]
                    origin = f"flux, page: '{row['raw_time'] or '—'}'"
                else:
                    start_time_utc = livescore.localize(row["naive_dt"], source_tz).astimezone(timezone.utc)
                    origin = f"page: '{row['raw_time']}'"
                shown = start_time_utc.astimezone(paris_tz).strftime('%d/%m %H:%M')

                if now_utc < start_time_utc < limit_date_utc:
                    matches.append({
                        "team1": team1, "team2": team2,
                        "start_time_utc": start_time_utc,
                        "event_id": row["event_id"],
                        "competition": competition_name
                    })
                    print(f"✅ (SCRAPING) [{competition_name}] {team1} vs {team2} — {shown} Paris ({origin})")
                else:
                    print(f"⏭️ (SCRAPING) [{competition_name}] Hors fenêtre 7j : {team1} vs {team2} — {shown} Paris")

            if skipped:
                print(f"⚠️ (SCRAPING) [{competition_name}] {len(skipped)} ligne(s) ignorée(s) : {' | '.join(skipped[:5])}")
                if len(skipped) == len(containers):
                    # Plus rien ne matche : le DOM a encore bougé, on loggue une
                    # empreinte de ligne pour pouvoir corriger les sélecteurs.
                    print(f"🔬 (SCRAPING) [{competition_name}] {livescore.describe_row(containers[0])}")
                details = " | ".join(skipped[:3]) + (" | …" if len(skipped) > 3 else "")
                self._report_scrape_issue(
                    competition_name,
                    f"{len(skipped)}/{len(containers)} ligne(s) ignorée(s) : {details}",
                    kind="lignes ignorées",
                )

            print(f"🎯 (SCRAPING) [{competition_name}] Total matchs extraits: {len(matches)}")
            return matches
        except Exception as e:
            print(f"❌ (SCRAPING) Erreur {competition_name}: {e}")
            self._report_scrape_issue(
                competition_name, f"exception {type(e).__name__} : {str(e)[:200]}",
                kind=f"exception {type(e).__name__}",
            )
            import traceback
            traceback.print_exc()
            return []

    async def send_match_to_slack_list(self, match_data):
        if not SLACK_WEBHOOK_URL: return
        paris_tz = pytz.timezone('Europe/Paris')
        local_time = match_data['start_time_utc'].astimezone(paris_tz)
        
        jours_fr = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
        nom_jour = jours_fr[local_time.weekday()]
        
        date_str = local_time.strftime("%d/%m")
        heure_str = local_time.strftime("%H:%M")
        date_complete = f"{nom_jour} {date_str}"
        
        payload = {
            "blocks": [
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": f"🏐 {match_data['team1']} vs {match_data['team2']}", "emoji": True}
                },
                {
                    "type": "section",
                    "fields": [
                        {"type": "mrkdwn", "text": f"*Compétition :*\n{match_data['competition']}"},
                        {"type": "mrkdwn", "text": f"*Date :*\n{date_complete} à {heure_str}"}
                    ]
                },
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": "Qui prend le match ? Réagissez avec ✅ ou répondez en thread 🧵"}
                },
                {"type": "divider"}
            ]
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(SLACK_WEBHOOK_URL, json=payload) as response:
                    if response.status != 200: print(f"⚠️ (SLACK) Erreur {response.status}")
        except Exception: pass

    # --- GESTION MISE À JOUR DISCORD ---
    async def update_discord_event_time(self, guild, discord_event_id, new_start_time):
        """Met à jour l'horaire d'un événement Discord existant."""
        try:
            event = guild.get_scheduled_event(int(discord_event_id))
            if event:
                await event.edit(
                    start_time=new_start_time,
                    end_time=new_start_time + timedelta(hours=2)
                )
                print(f"⏰ (DISCORD) Horaire mis à jour pour l'événement {event.name}")
        except Exception as e:
            print(f"❌ (DISCORD) Erreur mise à jour horaire : {e}")

    @tasks.loop(seconds=MATCH_CHECK_INTERVAL)
    async def check_matches_loop(self):
        print(f"🔍 (MATCHES) Démarrage check_matches_loop")
        print(f"   - bot.guild_id: {self.bot.guild_id}")

        guild = self.bot.get_guild(self.bot.guild_id)
        if not guild:
            print(f"❌ (MATCHES) Guild introuvable avec ID {self.bot.guild_id}")
            return

        print(f"✅ (MATCHES) Guild trouvée: {guild.name} (ID: {guild.id})")
        print(f"🔍 (MATCHES) Vérification (Mises à jour + Nouveautés)...")

        self._scrape_issues = []
        try:
            all_scraped_matches = []
            for comp in self.COMPETITIONS:
                t_filter = comp.get("teams_filter")
                matches = await self.scrape_livescore_matches(comp["url"], comp["name"], teams_filter=t_filter)
                all_scraped_matches.extend(matches)
                await asyncio.sleep(2)
            
            if not all_scraped_matches: return
            
            pronos_cog = self.bot.get_cog('PronosticsCog')
            new_matches_for_pronos = []
            discord_deadline = datetime.now(timezone.utc) + timedelta(days=5)
            
            print(f"📊 (MATCHES) Total matchs scrapés: {len(all_scraped_matches)}")

            for match in all_scraped_matches:
                print(f"🔎 (MATCHES) Traitement: {match['team1']} vs {match['team2']} ({match['competition']})")

                existing_match = database.get_match_by_event_id(match['event_id'])

                # --- CAS 1 : NOUVEAU MATCH ---
                if not existing_match:
                    print(f"✨ (NOUVEAU) {match['competition']} : {match['team1']} vs {match['team2']}")
                    await self.send_match_to_slack_list(match)

                    # (Logique de création existante...)
                    discord_event_id = None
                    should_create_discord = False
                    print(f"   - Competition: {match['competition']}, DISCORD_COMPETITIONS_NAMES: {self.DISCORD_COMPETITIONS_NAMES}")
                    print(f"   - Match time: {match['start_time_utc']}, Deadline: {discord_deadline}")

                    if match['competition'] in self.DISCORD_COMPETITIONS_NAMES:
                        if match['start_time_utc'] <= discord_deadline:
                            should_create_discord = True
                            print(f"   ✅ Conditions remplies pour création Discord")
                        else:
                            print(f"   ⏭️ Match trop lointain (> J-5)")
                    else:
                        print(f"   ⏭️ Competition non dans DISCORD_COMPETITIONS_NAMES")

                    if should_create_discord:
                        print(f"   📝 Tentative création event Discord...")
                        try:
                            event = await guild.create_scheduled_event(
                                name=f"[{match['competition']}] {match['team1']} vs {match['team2']}",
                                description=f"Match de {match['competition']}\n📊 Faites vos pronos !",
                                start_time=match['start_time_utc'],
                                end_time=match['start_time_utc'] + timedelta(hours=2),
                                entity_type=discord.EntityType.external,
                                location=f"{match['competition']} Handball",
                                privacy_level=discord.PrivacyLevel.guild_only
                            )
                            discord_event_id = event.id
                            print(f"   ✅ (DISCORD) Event créé: {event.name} (ID: {discord_event_id})")
                        except Exception as ex:
                            print(f"   ❌ (DISCORD) Erreur création event: {ex}")
                            import traceback
                            traceback.print_exc()

                    print(f"   💾 Sauvegarde en base de données...")
                    match_db_id = database.create_match(
                        None, match['event_id'], discord_event_id,
                        match['team1'], match['team2'], match['start_time_utc'],
                        competition=match['competition']
                    )
                    print(f"   💾 Match sauvegardé avec ID: {match_db_id}")
                    if discord_event_id and match_db_id:
                        new_matches_for_pronos.append({
                            'id': match_db_id, 'equipe1': match['team1'], 'equipe2': match['team2'],
                            'date_match': match['start_time_utc']
                        })
                        print(f"   📋 Ajouté à la liste des pronostics")
                    else:
                        print(f"   ⏭️ Pas ajouté aux pronostics (discord_event_id={discord_event_id}, match_db_id={match_db_id})")

                # --- CAS 2 : MATCH EXISTANT -> VÉRIFICATION HORAIRE ET J+5 ---
                else:
                    print(f"   🔄 Match existant en base (ID: {existing_match['id']}, discord_event_id: {existing_match['discord_event_id']})")
                    # A. Vérification Changement d'Horaire
                    try:
                        # On récupère l'heure en base
                        db_date = datetime.fromisoformat(existing_match['date_match'])
                        if db_date.tzinfo is None: db_date = db_date.replace(tzinfo=timezone.utc)
                        
                        # Comparaison (avec tolérance de 60s)
                        time_diff = abs((db_date - match['start_time_utc']).total_seconds())
                        
                        if time_diff > 300: # Plus de 5 minutes de différence
                            print(f"⚠️ (UPDATE) Changement horaire détecté pour {match['team1']} vs {match['team2']}")
                            
                            # 1. Update DB
                            database.update_match_time(existing_match['id'], match['start_time_utc'])
                            
                            # 2. Update Discord Event (si existe)
                            if existing_match['discord_event_id']:
                                await self.update_discord_event_time(guild, existing_match['discord_event_id'], match['start_time_utc'])
                                
                    except Exception as e:
                        print(f"❌ Erreur check horaire: {e}")

                    # B. Logique "Late Activation" pour Discord (J+5)
                    # Si le match n'a PAS d'event Discord, mais qu'il vient d'entrer dans la zone J+5
                    if not existing_match['discord_event_id'] and match['competition'] in self.DISCORD_COMPETITIONS_NAMES:
                        if match['start_time_utc'] <= discord_deadline:
                            try:
                                event = await guild.create_scheduled_event(
                                    name=f"[{match['competition']}] {match['team1']} vs {match['team2']}",
                                    description=f"Match de {match['competition']}\n📊 Faites vos pronos !",
                                    start_time=match['start_time_utc'],
                                    end_time=match['start_time_utc'] + timedelta(hours=2),
                                    entity_type=discord.EntityType.external,
                                    location=f"{match['competition']} Handball",
                                    privacy_level=discord.PrivacyLevel.guild_only
                                )
                                database.update_match_discord_event_id(existing_match['id'], event.id)
                                new_matches_for_pronos.append({
                                    'id': existing_match['id'], 'equipe1': match['team1'], 'equipe2': match['team2'],
                                    'date_match': match['start_time_utc']
                                })
                                print(f"✅ (DISCORD) Event créé tardivement (J-5 atteint).")
                            except Exception as ex: print(f"❌ (DISCORD) Création tardive : {ex}")

            print(f"📊 (MATCHES) Résumé: {len(new_matches_for_pronos)} nouveaux matchs pour pronostics")
            if new_matches_for_pronos and pronos_cog:
                print(f"   📤 Envoi vers création des messages de pronostics...")
                await pronos_cog.create_pronostic_messages_for_matches(new_matches_for_pronos)
            elif not pronos_cog:
                print(f"   ⚠️ PronosticsCog non trouvé!")

        except Exception as e:
            print(f"❌ (MATCHES) Erreur boucle : {e}")
            import traceback
            traceback.print_exc()
            self._report_scrape_issue("Synchro des matchs", f"exception {type(e).__name__} : {str(e)[:200]}",
                                      kind=f"exception {type(e).__name__}")
        finally:
            await self._flush_scrape_alert("Scraping des matchs en échec")

    # --- RESULTATS ---
    async def get_match_result(self, event_id, issues=None):
        """Score « x-y » si le match est terminé, sinon None.

        Les pannes (HTTP, exception) sont notées dans `issues` pour l'alerte.
        """
        issues = [] if issues is None else issues
        match_url = f"https://www.livescore.in/fr/match/{event_id}/"
        payload = {
            "url": match_url,
            "gotoOptions": {"waitUntil": "networkidle2", "timeout": 30000},
            "waitForSelector": {"selector": ".detailScore__wrapper", "timeout": 15000},
            "bestAttempt": True,
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(BROWSERLESS_CONTENT_API_URL, json=payload, timeout=60) as resp:
                    if resp.status != 200:
                        # Sans ce log, un token Browserless invalide (401) laisse les
                        # matchs sans résultat sans aucune trace.
                        body = (await resp.text())[:200]
                        print(f"❌ (RESULTATS) Match {event_id} : HTTP {resp.status} : {body}")
                        self._report_scrape_issue("Résultats", f"match `{event_id}` : Browserless HTTP {resp.status} : {body[:120]}",
                                                  kind=f"browserless HTTP {resp.status}", bucket=issues)
                        return None
                    html = await resp.text()
            soup = BeautifulSoup(html, 'html.parser')
            status = soup.find('span', class_='fixedHeaderDuel__detailStatus')
            if not status or "Terminé" not in status.get_text(): return None
            wrapper = soup.find('div', class_='detailScore__wrapper')
            if not wrapper: return None
            scores = [s.get_text(strip=True) for s in wrapper.find_all('span') if s.get_text(strip=True).isdigit()]
            if len(scores) < 2: return None
            return f"{scores[0]}-{scores[1]}"
        except Exception as e:
            print(f"❌ (RESULTATS) Match {event_id} : {type(e).__name__} : {e}")
            self._report_scrape_issue("Résultats", f"match `{event_id}` : {type(e).__name__} : {str(e)[:150]}",
                                      kind=f"exception {type(e).__name__}", bucket=issues)
            return None

    async def update_discord_event_with_result(self, discord_event_id, team1, team2, score):
        if not discord_event_id: return
        try:
            guild = self.bot.get_guild(self.bot.guild_id)
            event = guild.get_scheduled_event(int(discord_event_id))
            if event:
                new_desc = f"🏐 RÉSULTAT FINAL : {score}\n\n{event.description}"
                new_name = f"[TERMINÉ] {score} - {event.name}"
                if len(new_name) > 100: new_name = new_name[:97] + "..."
                if event.status == discord.EventStatus.scheduled: await event.edit(name=new_name, description=new_desc)
                elif event.status in [discord.EventStatus.active, discord.EventStatus.completed]: await event.edit(description=new_desc)
        except Exception: pass

    async def _internal_check_and_process_results(self):
        now_utc = datetime.now(timezone.utc)
        matches = database.get_matches_to_check_results(now_utc - timedelta(days=10))
        if not matches: return 0
        pronos_cog = self.bot.get_cog('PronosticsCog')
        count = 0
        issues = []
        try:
            count = await self._process_results(matches, pronos_cog, issues)
        finally:
            await self._flush_scrape_alert("Récupération des résultats en échec", issues)
        return count

    async def _process_results(self, matches, pronos_cog, issues):
        count = 0
        for m in matches:
            match = dict(m)
            try:
                res = await self.get_match_result(match['event_id'], issues)
                if res:
                    # process_match_result enregistre le résultat ET règle les pronos
                    # dans la même transaction. Sans le cog pronos, on n'écrit RIEN :
                    # l'ancien repli stockait le score (« 25-23 ») à la place du
                    # résultat (« 1 »), et le match, marqué traité, n'était jamais payé.
                    # Laissé sans résultat, il sera repris au prochain passage.
                    if not pronos_cog:
                        print(f"⚠️ (RESULTATS) Match {match['id']} : cog pronostics absent, résultat différé.")
                        continue
                    pronos_cog.process_match_result(match['id'], res)

                    await self.update_discord_event_with_result(
                        match['discord_event_id'], match['equipe1'], match['equipe2'], res
                    )
                    count += 1
                    await asyncio.sleep(5)
            except Exception as e:
                print(f"❌ (RESULTATS) Match {match.get('id')} : {type(e).__name__} : {e}")
                self._report_scrape_issue("Résultats", f"match #{match.get('id')} : {type(e).__name__} : {str(e)[:150]}",
                                          kind=f"exception {type(e).__name__}", bucket=issues)
        return count

    @tasks.loop(seconds=RESULTS_CHECK_INTERVAL)
    async def check_results_loop(self):
        paris = pytz.timezone('Europe/Paris')
        if 16 <= datetime.now(paris).hour < 24: await self._internal_check_and_process_results()

    @check_rss_loop.before_loop
    @check_matches_loop.before_loop
    @check_results_loop.before_loop
    async def before_loops(self): await self.bot.wait_until_ready()

    @commands.command(name='forcesync', aliases=['fs'])
    @commands.has_permissions(administrator=True)
    async def force_sync_command(self, ctx):
        await ctx.send("🔄 Synchro...", ephemeral=True)
        await self.check_matches_loop.coro(self)
        await ctx.send("✅ Fait.", ephemeral=True)

    @commands.command(name='checkresults', aliases=['cr'])
    @commands.has_permissions(administrator=True)
    async def check_results_command(self, ctx):
        await ctx.send("🔄 Résultats...", ephemeral=True)
        c = await self._internal_check_and_process_results()
        await ctx.send(f"✅ {c} traités.", ephemeral=True)

async def setup(bot):
    await bot.add_cog(EventsCog(bot))
