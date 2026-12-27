# Help translate · Beim Übersetzen helfen

Many translations started as AI drafts. **Does a label sound odd in your native language?**
Even one word helps. You only need a GitHub account to send a correction.

Viele Übersetzungen stammen ursprünglich von einer KI. **Klingt etwas in deiner Muttersprache ungewohnt?**
Schon eine Korrektur hilft. Zum Mitmachen reicht ein GitHub-Konto.

1. **Demo** · Try the app in your language. Probiere die App in deiner Sprache aus.
2. **Edit / Bearbeiten** · If asked, choose **Fork this repository**. Bestätige bei Bedarf **Fork this repository**.
   Change only the text after the first `=`. Ändere nur den Text nach dem ersten `=`.
3. **Commit changes… → Propose changes → Create pull request** · A short title is enough. Ein kurzer Titel reicht.

We [credit you and link your PR](../CONTRIBUTORS.md) after it merges.
Nach dem Zusammenführen [verlinken wir dich und deinen PR](../CONTRIBUTORS.md).

| Language / Sprache | Demo | GitHub |
| --- | --- | --- |
| العربية | [Demo](https://fridge-demo.r-mueller.net/sprache/ar) | [تعديل](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/ar.lang) |
| Čeština | [Demo](https://fridge-demo.r-mueller.net/sprache/cs) | [Upravit](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/cs.lang) |
| Dansk | [Demo](https://fridge-demo.r-mueller.net/sprache/da) | [Redigér](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/da.lang) |
| Deutsch | [Demo](https://fridge-demo.r-mueller.net/sprache/de) | [Bearbeiten](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/de.lang) |
| Deutsch (Schweiz) | [Demo](https://fridge-demo.r-mueller.net/sprache/de-ch) | [Bearbeiten](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/de-ch.lang) |
| English | [Demo](https://fridge-demo.r-mueller.net/sprache/en) | [Edit](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/en.lang) |
| Español | [Demo](https://fridge-demo.r-mueller.net/sprache/es) | [Editar](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/es.lang) |
| Suomi | [Demo](https://fridge-demo.r-mueller.net/sprache/fi) | [Muokkaa](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/fi.lang) |
| Français | [Demo](https://fridge-demo.r-mueller.net/sprache/fr) | [Modifier](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/fr.lang) |
| Italiano | [Demo](https://fridge-demo.r-mueller.net/sprache/it) | [Modifica](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/it.lang) |
| Lëtzebuergesch | [Demo](https://fridge-demo.r-mueller.net/sprache/lb) | [Änneren](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/lb.lang) |
| Nederlands | [Demo](https://fridge-demo.r-mueller.net/sprache/nl) | [Bewerken](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/nl.lang) |
| Norsk | [Demo](https://fridge-demo.r-mueller.net/sprache/no) | [Rediger](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/no.lang) |
| Polski | [Demo](https://fridge-demo.r-mueller.net/sprache/pl) | [Edytuj](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/pl.lang) |
| Português | [Demo](https://fridge-demo.r-mueller.net/sprache/pt) | [Editar](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/pt.lang) |
| Русский | [Demo](https://fridge-demo.r-mueller.net/sprache/ru) | [Изменить](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/ru.lang) |
| Svenska | [Demo](https://fridge-demo.r-mueller.net/sprache/sv) | [Redigera](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/sv.lang) |
| Türkçe | [Demo](https://fridge-demo.r-mueller.net/sprache/tr) | [Düzenle](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/tr.lang) |
| Українська | [Demo](https://fridge-demo.r-mueller.net/sprache/uk) | [Редагувати](https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/uk.lang) |

## One example · Ein Beispiel

```diff
-stock=Valores
+stock=Existencias
```

Here `stock` means the drinks on the shelf. Keep `stock=` as it is.
In Spanish, `Existencias` makes that clearer. Try searching for `dashboard_subtitle=`
or the six short `nav_` labels on the phone. A title like *Fix Spanish stock label*
is enough. You can leave the rest of the pull request form as it is.

Hier geht es um den Getränkebestand. Für die spanische Übersetzung passt
`Existencias` besser. `stock=` bleibt stehen. Ein guter Einstieg ist der Text
unter der Überschrift der Startseite (`dashboard_subtitle=`) oder einer der sechs
kurzen Menüpunkte auf dem Handy (`nav_`). Als Titel reicht zum Beispiel
*Spanische Bestandsanzeige korrigiert*. Das restliche Formular kannst du so lassen.

<details>
<summary>More ways to help · Weitere Möglichkeiten</summary>

Compare the same key in [English](en.lang) or [German](de.lang). The `usage_`
lines explain optional usage statistics. If one is missing in your language,
you can copy that line from the English file and translate its value.
You can open your pull request directly. No separate issue is needed.

Vergleiche bei Bedarf denselben Eintrag auf [Deutsch](de.lang) oder [Englisch](en.lang).
Fehlt in deiner Sprache ein Text zur freiwilligen Nutzungsstatistik (`usage_`),
kannst du die entsprechende Zeile aus der deutschen Datei übernehmen und übersetzen.
Du kannst deinen Pull Request direkt erstellen. Ein eigenes Issue brauchst du dafür nicht.

</details>
