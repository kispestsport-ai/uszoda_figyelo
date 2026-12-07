# Uszoda piacfigyelő

A budapesti uszodák és fürdők honlapjait figyeli naponta: árváltozás, akció, hír, új szolgáltatás, nyitvatartás.
Kispesti Uszoda és Sportközpont, belső használatra.

## Hol látod az eredményt

| Hol | Mi van ott |
|---|---|
| **HIREK.md** | Hírfal: az elmúlt 60 nap változásai naponként, a legfrissebb elöl. A GitHub szépen megjeleníti. |
| **Issues fül** | Minden változásról készül egy feladatkártya. Ezeken lehet intézni a dolgokat: hozzászólni, kollégához rendelni, és lezárni, ha valaki megnézte. A címke mutatja a fajtáját (Ár, Akció, hír, Szolgáltatás, Nyitvatartás, Új oldal). |
| **ALLAPOT.md** | Melyik honlap érhető el, hány aloldalt figyel a program, és hol van hiba. |
| **docs/index.html** | Kereshető, szűrhető hírfal (kategória, kerület). Letöltve böngészőben megnyitható, vagy GitHub Pages-en közzé lehet tenni (lásd lent). |

## Beállítás (egyszer kell, kb. 20 perc)

1. **GitHub fiók létrehozása.** A https://github.com/signup oldalon, az intézményi e-mail címmel. Érdemes kétlépcsős azonosítást bekapcsolni.
2. **Új tároló (repository).** Jobb felső sarok, **+** jel, **New repository**. Név: `uszoda-piacfigyelo`, láthatóság: **Private**. Create repository.
3. **Fájlok feltöltése.** A tároló oldalán **uploading an existing file** link, majd húzd be a kicsomagolt mappa teljes tartalmát. A `.github` mappa rejtett lehet: Windowsban a Fájlkezelő *Nézet, Rejtett elemek* opciójával látszik. Ha a feltöltés kihagyja, a tárolóban **Add file, Create new file**, név: `.github/workflows/figyeles.yml`, és másold bele a fájl tartalmát. Végül **Commit changes**.
4. **Írási jog a futtatásnak.** Settings, Actions, General, lent a *Workflow permissions* résznél: **Read and write permissions**. Save.
5. **Első futtatás.** Actions fül, bal oldalt **Napi figyelés**, **Run workflow**. Pár perc múlva zöld pipa jelzi, hogy lefutott.

Az első futás csak felveszi a kiinduló állapotot, ezért még nem jelez változást. A második naptól jelennek meg a hírek.
Ezután a program minden reggel magától fut.

## Teendő az első futás után

Nyisd meg az **ALLAPOT.md** fájlt:

- **Nincs megadva honlap:** ezeknél a `config/forrasok.yaml` fájlban a `honlap: ""` részbe kell beírni a címet. A fájlt a GitHubon a ceruza ikonnal lehet szerkeszteni.
- **Nyitóoldal nem érhető el:** a cím hibás, vagy a honlap tiltja az automatikus letöltést. Javítsd a címet, vagy állítsd be az `aktiv: false` mezőt.
- **0 figyelt oldal:** a program nem talált árak, hírek stb. linket. Az `oldalak:` mezőben kézzel is meg lehet adni a címeket, például az árlista PDF-et:

```yaml
  - {id: pelda, nev: "Példa Uszoda", kerulet: "X.", honlap: "https://pelda.hu/", oldalak: ["https://pelda.hu/arlista.pdf"]}
```

## Ha egy forrás túl sok, értelmetlen változást jelez

Ilyenkor a honlap minden nap más szöveget mutat, például dátumot vagy számlálót. Az érintett forráshoz add hozzá a zajos sorok mintáját:

```yaml
  - {id: pelda, ..., kizart_sorok: ["Mai látogatók", "Frissítve"]}
```

Másik megoldás a `min_valtozott_sor: 3` mező: így csak akkor jelez, ha legalább 3 sor változott.

## Közzététel weboldalként (nem kötelező)

Privát tárolóból a GitHub Pages csak fizetős csomaggal (GitHub Pro) működik. Ha erre van igény: Settings, Pages, Source: *Deploy from a branch*, ág: `main`, mappa: `/docs`. Ingyenes változat nélküle: a HIREK.md és az Issues fül teljesen elég a napi használathoz.

## Működés röviden

- `config/forrasok.yaml`: a figyelt létesítmények és a beállítások.
- `figyelo/main.py`: letölti a nyitóoldalt, megkeresi rajta az árak, akciók, szolgáltatások és nyitvatartás linkeket (forrásonként legfeljebb 6 darabot), és mindegyik oldal szövegét összeveti az előző napival. Ha a változott sorokban forintösszeg van, árváltozásként jelzi. PDF árlistát is olvas.
- `adatok/`: az oldalak utolsó állapota és az összes esemény. Ezt a program kezeli, kézzel nem kell hozzányúlni.
- `.github/workflows/figyeles.yml`: a napi időzítés (6:17, nyári időszámításban 7:17).

Ha a GitHub 60 napig nem lát változást a tárolóban, szünetelteti az időzített futást. A napi mentések ezt általában megelőzik. Ha mégis leállna, az Actions fülön egy kattintással újra lehet indítani.
