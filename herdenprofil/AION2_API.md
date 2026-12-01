# Aion 2 – inoffizielle API (Region EU / Global)

> **Es gibt keine offizielle Dokumentation.** Die hier beschriebenen Endpoints
> sind die, die NCSofts eigene Charakterseite (plaync.com) nutzt. Sie sind
> **undokumentiert und können sich jederzeit ändern.** Alle Felder unten wurden
> gegen echte Live-Antworten verifiziert (Stand: Umsetzung dieses Cogs).

## Beste externe Referenzen
Mangels offizieller Doku sind reverse-engineerte Clients die „Doku":

| Projekt | Sprache | Nutzen |
|---|---|---|
| [nuriland/aion2-api](https://github.com/nuriland/aion2-api) · [pkg.go.dev](https://pkg.go.dev/github.com/nuriland/aion2-api) | Go | Beste Quelle: dokumentiert Endpoints, Parameter und Typen |
| [axsddlr/aion2_api](https://github.com/axsddlr/aion2_api) | Python | Notices/Events/Serverpopulation, Caching-Muster |
| [nklsgod/AION-2-Character-Check](https://github.com/nklsgod/AION-2-Character-Check) | JS | Charakter-Lookup |

Live-Vergleich / Referenz-Darstellung: [shugo.gg](https://shugo.gg).

## Hosts
| Host | Zweck |
|---|---|
| `https://api-search.plaync.com/aion2global/search/v2` | Charakter-Suche (Global) |
| `https://aion2.plaync.com` | Charakterdaten + Spiel-Kataloge |
| `https://profileimg.plaync.com` | Charakter-Portraits |
| `https://assets.playnccdn.com/static-aion2-gamedata/resources/` | Item-/Icon-Grafiken |

Global-Regionen (Parameter `region`, NC nennt es „shard"): `eu`, `nae`, `naw`,
`la` (SA), `as` (Asia). KR/TW laufen über andere Hosts.

## Endpoints

Gemeinsame Pflichtparameter der meisten Calls: `region` (z. B. `eu`),
`localeInfo` (z. B. `de-DE`, `en-US`).

### 1) Server-Liste
```
GET https://aion2.plaync.com/<locale>/api/gameinfo/servers?region=eu&localeInfo=de-DE
```
`<locale>` ist der kleingeschriebene Sprachpfad, z. B. `/de-de`.
```json
{ "serverList": [ { "raceId": 2, "serverId": 2306, "serverName": "Azphel", "serverShortName": "AZP" } ] }
```
`raceId`: 1 = Elyos, 2 = Asmodier. Die `serverId` ist **Pflicht** für die Suche.

### 2) Klassen-Katalog (für lokalisierte Klassennamen)
```
GET https://aion2.plaync.com/<locale>/api/gameinfo/classes?region=eu&localeInfo=de-DE
```
```json
{ "classList": [ { "id": 6, "name": "Elementalist", "text": "Beschwörer" } ] }
```
`name` = stabiler englischer Slug, `text` = lokalisierter Anzeigename.

### 3) Charakter-Suche
```
GET https://api-search.plaync.com/aion2global/search/v2/character
    ?keyword=<name>&region=eu&localeInfo=de-DE&raceId=<1|2>&serverId=<id>&page=1&size=20
```
- `raceId` muss **1 oder 2** sein (0 unzuverlässig). `serverId` ist **Pflicht**
  (0 = „alle" liefert leer). Beides ergibt sich aus der Server-Liste.
```json
{ "list": [ {
    "characterId": "jzTj…OE%3D",      // bereits URL-kodiert! (unquote vor Folge-Calls)
    "name": "<strong>XardasDark</strong>",  // HTML-Tags entfernen
    "race": 2, "pcId": 23, "level": 45,
    "serverId": 2306, "serverName": "Azphel",
    "profileImageUrl": "/game_profile_images/…",  // relativ → profileimg-Host voranstellen
    "region": "eu"
  } ],
  "pagination": { "page": 1, "size": 20, "total": 1, "endPage": 1 } }
```

### 4) Charakter-Info
```
GET https://aion2.plaync.com/api/character/info
    ?region=eu&localeInfo=de-DE&serverId=<id>&characterId=<id>
```
> **Hinweis:** Dieser Endpoint lokalisiert **nicht** – Klassen-/Item-/Titelnamen
> kommen englisch zurück (Item-Level-Bezeichnung sogar koreanisch). Lokalisierte
> Namen gibt es nur über die Kataloge (Klassen oben; Items/Titel via Dictionary).
```json
{
  "profile": {
    "characterName": "XardasDark", "characterLevel": 45,
    "className": "Spiritmaster",            // englischer Anzeigetext (nicht der Slug)
    "combatPower": 135483,                  // = KK/Kampfkraft
    "raceId": 2, "raceName": "Asmodians",
    "serverName": "Azphel",
    "regionName": "KuhMuhNisten",           // ← hier steht die LEGION/Gilde
    "titleName": "Vanguard of Atreia",      // angezeigter Titel
    "titleGrade": "Special", "titleId": 29033002,
    "profileImage": "https://profileimg.plaync.com/…"
  },
  "stat":  { "statList": [ /* … */ { "type": "ItemLevel", "value": 2656 } ] },
  "title": { "ownedCount": 234, "totalCount": 307,
             "titleList": [ /* GENAU die 3 ausgerüsteten Stat-Titel */ ] },
  "ranking": { "rankingList": null },
  "daevanion": { "boardList": [ /* … */ ] }
}
```
**Gear Score / iStufe:** steht als `stat.statList`-Eintrag mit `type == "ItemLevel"`
(`value`). Nicht berechnen – direkt übernehmen.

**Ausgerüstete Stat-Titel:** `title.titleList` enthält **genau die ausgerüsteten**
Stat-Titel (je einer pro `equipCategory` `Attack`/`Defense`/`Etc`) – **nicht** den
gesamten Katalog. Jeder hat `name`, `grade`, `equipStatList: [{desc}]`.

### 5) Charakter-Equipment
```
GET https://aion2.plaync.com/api/character/equipment
    ?region=eu&localeInfo=de-DE&serverId=<id>&characterId=<id>
```
```json
{
  "equipment": {
    "equipmentList": [ {
      "slotPos": 1, "slotPosName": "MainHand",
      "id": 110630048, "name": "Spiritforged Orb",
      "grade": "Unique",            // stabil englisch: Unique/Legend/Special/Rare/Normal
      "enchantLevel": 10, "exceedLevel": 0,  // exceedLevel = Durchbruch/Breakthrough
      "icon": "https://assets.playnccdn.com/…"
    } ],
    "skinList": [ /* Skins, gleicher Aufbau */ ]
  },
  "petwing": {
    "pet":      { "id": 1278, "name": "Chonky Hamster", "level": 3, "icon": "…" },
    "wing":     { "id": 40201400, "name": "Kromede Wings", "grade": "Unique", "enchantLevel": 0, "icon": "…" },
    "wingSkin": { "id": null, "name": null, "grade": null, "enchantLevel": null, "icon": null }
  },
  "skill": { "skillList": [ /* … */ ] }
}
```
**Arcana** stehen in `equipmentList` mit `slotPos >= 41` (`slotPosName` = `Arcana1`…`Arcana5`).

### 6) Item-Detail (optional, pro Item)
```
GET https://aion2.plaync.com/api/character/equipment/item
    ?region=eu&localeInfo=de-DE&serverId=<id>&characterId=<id>&id=<itemId>&enchantLevel=<n>&slotPos=<n>
```
Liefert Stats/Stones/Quellen eines Items. `level` = benötigtes Char-Level (nicht
Item-Level). Für Gear Score **nicht nötig** (siehe `ItemLevel`-Stat oben).

## Rate-Limit & Fairness
- Dokumentiert ~**60 Requests/Minute**, mit `Retry-After`-Header und `ETag`.
- Dieser Cog drosselt konservativ auf **≤ 1 Request/Sekunde pro Host**, nutzt
  `If-None-Match`/ETag, cached Antworten und macht exponentielles Backoff mit
  Jitter bei `429`/`5xx`. So bleiben wir weit unter der Grenze und riskieren
  keine temporäre Sperre.

## Lokalisierung (Deutsch)
- **Klassennamen:** über den Klassen-Katalog (en→de via `name`-Slug, siehe oben).
- **Fraktion:** aus `raceId` (1=Elyos, 2=Asmodier).
- **Item-, Titel-, Flügel- und Pet-Namen:** liefert plaync für EU **nur
  englisch**. Deutsche Namen zieht der Cog aus shugos **Bulk-Katalogen** (Modul
  `translate.py`), die einmal geladen und im Speicher gehalten werden
  (TTL ~7 Tage). Die `/data/`-Endpunkte brauchen Browser-Header
  (`X-Requested-With`, `Sec-Fetch-*`, `Referer`), sonst `403`:

  ```
  GET https://shugo.gg/data/i18n/<lang>/items/names.json
      { "<itemId>": "Geistgeschmiedeter Orb",
        "wing:<id>": "Kromedes Flügel",     // Flügel
        "pet:<id>":  "Stämmiger Hamster" }  // Pets
  GET https://shugo.gg/data/i18n/<lang>/titles.json
      { "titles": { "<id>": { "name": "…", "how": "…" } }, "statLabels": {…} }
  ```

  Reguläre Item-IDs stimmen mit plaync überein; Flügel/Pets liegen unter den
  Präfix-Keys `wing:`/`pet:`. **Arcana** haben bei shugo (bewusst) **keine**
  deutsche Übersetzung und bleiben – wie auf shugo selbst – englisch.
  Bewusste externe Abhängigkeit von shugo; bei Ausfall bleibt Englisch.

## Bekannte Grenzen
- Keine Account→Charakter-Verknüpfung: Charaktere nur per Name+Server suchbar.
- Deutsche Namen hängen an shugo.gg (keine plaync-Quelle für EU); Arcana englisch.
- Alles undokumentiert; bei NC-Änderungen hilft `/herdenprofil debug`.
