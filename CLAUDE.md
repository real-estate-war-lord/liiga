# Liiga Lab – ohjeet Claudelle

Santerin tutkimuksellinen Liiga-ennusteprojekti. Kirjoita suomeksi ja lyhyesti. Ei loppuun liitettäviä tiivistelmiä.

## Päätökset, jotka pitävät
- Sarja on Liiga, ei NHL.
- Malli käyttää jatkossa vain kuluvan kauden dataa (päätös 28.10.2026). Edellinen kausi on mukana vain lähtötasona.
- Näkökulma on tutkimuksellinen: jokainen uusi tekijä testataan (log loss -ero ja luottamusväli) ennen kuin se otetaan malliin. Hylätyt tekijät kirjataan `factors`-listaan perusteluineen.
- Markkinavertailu tehdään ennakkorekisteröinnillä tulevista peleistä. Historiallisia kertoimia ei ole.

## Työtapa
- `docs/index.html` ja `data/latest.json` ovat rakennettuja tiedostoja. Muokkaa `site/template.html` tai `model/liiga.py`.
- Testiajo ilman verkkoa: `python3 model/liiga.py --games <tallennettu ottelusyöte> --no-stats`. liiga.fi ei aukea Clauden pilviympäristöstä, mutta GitHub Actionsista aukeaa.
- `data/picks.json` on ennakkorekisteröinti: olemassa olevia rivejä ei saa muuttaa, paitsi tuloksen kuittaus.
- Tarkista sivu selaimessa (myös 390 px leveydellä) ennen commitia. Sivua käytetään pääosin puhelimella.
- `data/latest.json`-skeeman muutos vaatii vastaavan muutoksen templaten JS:ään samassa commitissa.

## Ulkoasu
- Macro Dashboard -linja (am-dashboard-fi): tumma sivupalkki, Familjen Grotesk (otsikot), Inter (teksti), IBM Plex Mono (luvut, chipit, taulukko-otsikot), paneelit mustalla yläreunalla. Yksi vaalea teema.
- Värit: koti vihreä #1C6B5C, vieras terrakotta #B0331B, jatkoaika neutraali. Älä lisää uusia värejä ilman syytä.
- Ei KPI-laatikoita. Ensimmäisenä näytetään se, mikä vaatii huomiota.
- Sivupalkin kohdat ryhmitellään väliotsikoilla.

## Tila
- Sivu ja monikautiset tutkimusosiot (evaluation, calibration, factors, live.params) on tuotu Liiga Manager -artifactista 24.11.2026. Putki säilyttää ne. Ilmiöiden kuluvan kauden rivit (kotietu, tasapelit, jatkoaika) päivittyvät joka ajossa.
- Päivittäinen kalibrointi (4.12.2026): joka ajossa kotietu, 1X2-kalibrointi (raja-arvot, kulmakerroin) ja jatkoaikaosuus sovitetaan kuluvalla kaudella kutistaen kohti V2:n arvoja. Uudet arvot otetaan käyttöön vain, jos ne olivat kauden walk-forward-testissä vähintään yhtä hyviä kuin V2 (`recalibrate()`). Tulos: `latest.json` → `recal`, historia `data/params_history.json`.
- `model/liiga.py` on kirjoitettu uudelleen 28.11.2026, koska alkuperäistä koodia ei ollut tallessa. Ennustekerroksen kertoimet ovat V2:n. Voimalukujen sovitus on kalibroitu V2:n lukuihin (RMSE 0,004), ei kopio.
- Kokoonpanon vahvuus lasketaan, mutta sitä ei käytetä ottelukohtaisena tekijänä tulevissa otteluissa (kokoonpano ei ole tiedossa etukäteen).
- Julkaisu: workflow kopioi `docs/`-kansion `gh-pages`-haaraan. Älä puske `gh-pages`-haaraan käsin.
- GitHub Pages -sivulla kuittaukset tallentuvat selaimen muistiin ja valintaloki luetaan kentästä `picks`. Claude-avustaja toimii vain Claude-artifactissa.
