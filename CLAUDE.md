# Liiga Lab – ohjeet Claudelle

Santerin tutkimuksellinen Liiga-ennusteprojekti. Kirjoita suomeksi ja lyhyesti. Ei loppuun liitettäviä tiivistelmiä.

## Päätökset, jotka pitävät
- Sarja on Liiga, ei NHL.
- Malli käyttää jatkossa vain kuluvan kauden dataa (päätös 28.10.2026). Edellinen kausi on mukana vain lähtötasona.
- Näkökulma on tutkimuksellinen: jokainen uusi tekijä testataan (log loss -ero ja luottamusväli) ennen kuin se otetaan malliin. Hylätyt tekijät kirjataan `factors`-listaan perusteluineen.
- Markkinavertailu tehdään ennakkorekisteröinnillä tulevista peleistä. Historiallisia kertoimia ei ole.

## Työtapa
- `docs/index.html` on rakennettu tiedosto. Muokkaa `site/template.html` tai `data/latest.json` ja aja `python3 tools/build_site.py`.
- Tarkista sivu selaimessa (myös 390 px leveydellä) ennen commitia. Sivua käytetään pääosin puhelimella.
- `data/latest.json`-skeeman muutos vaatii vastaavan muutoksen templaten JS:ään samassa commitissa.

## Ulkoasu
- Macro Dashboard -linja (am-dashboard-fi): tumma sivupalkki, Familjen Grotesk (otsikot), Inter (teksti), IBM Plex Mono (luvut, chipit, taulukko-otsikot), paneelit mustalla yläreunalla. Yksi vaalea teema.
- Värit: koti vihreä #1C6B5C, vieras terrakotta #B0331B, jatkoaika neutraali. Älä lisää uusia värejä ilman syytä.
- Ei KPI-laatikoita. Ensimmäisenä näytetään se, mikä vaatii huomiota.
- Sivupalkin kohdat ryhmitellään väliotsikoilla.

## Tila
- Sivu ja viimeisin data (24.11.2026) on tuotu Liiga Manager -artifactista.
- Mallin koodi ei ole vielä repossa, ks. `model/README.md`.
- GitHub Pages -sivulla kuittaukset tallentuvat selaimen muistiin ja valintaloki luetaan kentästä `picks`. Claude-avustaja toimii vain Claude-artifactissa.
