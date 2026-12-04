# Liiga

Liigan runkosarjan 2026–27 ennuste- ja tutkimusmalli. Tutkimuksellinen projekti: toteutuneesta datasta ennustetaan otteluita ja kautta, ja ilmiöt testataan tilastollisesti.

**Sivu (puhelimella):** https://real-estate-war-lord.github.io/liiga/

## Rakenne

| Kansio | Sisältö |
|---|---|
| `docs/` | Rakennettu sivu. Workflow kopioi sen `gh-pages`-haaraan, josta GitHub Pages julkaisee. Ei muokata käsin. |
| `site/template.html` | Sivun ulkoasu ja logiikka (Liiga Manager). Datan paikka on `/*__DATA__*/`. |
| `data/latest.json` | Mallin viimeisin tuloste: ennusteet, simulaatio, joukkueet, maalivahdit, ilmiöt. |
| `tools/build_site.py` | Yhdistää templaten ja datan → `docs/index.html`. |
| `model/liiga.py` | Putki: haku liiga.fi:stä, voimaluvut, ennusteet, simulaatio, huomiot, valintaloki. |
| `model/prior_2026.json` | Edellisen kauden voimaluvut lähtötasoksi. |
| `data/params_history.json` | Päivittäisen kalibroinnin parametrit ja testitulos ajoittain. |
| `data/picks.json` | Ennakkorekisteröity valintaloki. Rivejä ei muuteta jälkikäteen. |
| `data/cache/` | Ottelukohtaiset tilastot (kokoonpanot, maalivahdit, jäähyt). |
| `.github/workflows/update.yml` | Ajastus kahdesti päivässä ja julkaisu. |

## Päivitys

Automaattisesti noin klo 6–7 ja 16 Suomen aikaa sekä aina, kun malliin tai sivuun pusketaan muutos. Käsin:

```
python3 model/liiga.py && python3 tools/build_site.py
```

## Malli lyhyesti (V2)

- Joukkueen hyökkäys- ja puolustusvoima: 50 % maalit + 50 % xG (60 min), harjaregressio, kotietu 1,11.
- Ottelun 1X2 järjestetyllä logitilla odotettujen maalien erosta.
- Kokoonpanon vahvuus on ainoa ottelukohtainen lisätekijä, joka paransi ennusteita testeissä.
- Edellinen kausi lähtötasona, paino (10/(10+n))².
- Erillinen jatkoaika-/voittolaukausmalli.
- Päivittäinen kalibrointi: kotietu, 1X2-kalibrointi ja jatkoaikaosuus sovitetaan joka ajossa kuluvalla kaudella (kutistus kohti V2:ta) ja otetaan käyttöön vain, jos ne pärjäsivät kauden walk-forward-testissä vähintään yhtä hyvin kuin V2.
- Kausisimulaatio 20 000 toistoa.
- Testikaudet (1 099 ottelua): log loss 1,0414, osumatarkkuus 48,2 % (perustaso 1,0614 ja 44,4 %).

Testatut ja hylätyt tekijät perusteluineen: sivun kohta *Ilmiöt ja tekijät* ja `data/latest.json` → `factors`.
