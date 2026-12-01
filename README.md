# Vse strani

Slovenske novice iz levih, sredinskih in desnih medijev na enem mestu (po zgledu Ground News).

- `build.py` prebere RSS vire, obdrži politiko, gospodarstvo in svet, združi članke o istem dogodku in zapiše `site/index.html`.
- `template.html` je videz strani.
- `.github/workflows/update.yml` stran samodejno posodobi 3x na dan na GitHub Pages; gumb **Run workflow** jo posodobi takoj.

Viri in njihova razvrstitev (L/C/R) so na vrhu `build.py` v seznamu `SOURCES`.

Stran: https://rozicrt5.github.io/vse-strani/

Lokalno: `python3 build.py`, nato odpri `site/index.html`.
