# Liiga Lab

Liigan runkosarjan 2026–27 ennuste- ja tutkimusmalli. Tutkimuksellinen projekti: toteutuneesta datasta ennustetaan otteluita ja kautta, ja ilmiöt testataan tilastollisesti.

**Sivu (puhelimella):** https://real-estate-war-lord.github.io/liiga-lab/

## Rakenne

| Kansio | Sisältö |
|---|---|
| `docs/` | Julkaistu sivu (GitHub Pages). Rakennetaan skriptillä, ei muokata käsin. |
| `site/template.html` | Sivun ulkoasu ja logiikka (Liiga Manager). Datan paikka on `/*__DATA__*/`. |
| `data/latest.json` | Mallin viimeisin tuloste: ennusteet, simulaatio, joukkueet, maalivahdit, ilmiöt. |
| `tools/build_site.py` | Yhdistää templaten ja datan → `docs/index.html`. |
| `model/` | Mallin koodi (datan haku liiga.fi:stä, sovitus, simulaatio). Ks. `model/README.md`. |

## Päivitys

```
python3 tools/build_site.py
```

## Malli lyhyesti (V2)

- Joukkueen hyökkäys- ja puolustusvoima maaleista ja xG:stä, kotietu 1,11.
- Kokoonpanon vahvuus on ainoa ottelukohtainen lisätekijä, joka paransi ennusteita testeissä.
- Edellinen kausi lähtötasona, paino (10/(10+n))².
- Erillinen jatkoaika-/voittolaukausmalli.
- Kausisimulaatio 20 000 toistoa.
- Testikaudet (1 099 ottelua): log loss 1,0414, osumatarkkuus 48,2 % (perustaso 1,0614 ja 44,4 %).

Testatut ja hylätyt tekijät perusteluineen: sivun kohta *Ilmiöt ja tekijät* ja `data/latest.json` → `factors`.
