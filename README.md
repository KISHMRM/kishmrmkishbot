# Daily fund ownership report

This repository sends a daily Telegram report to `@FUNDMRM` for qualifying changes in holdings of leveraged, sector-specific, and equity funds.

## Rule

For each fund and listed share, the script compares the daily change in the fund's reported holding with the issuer's total outstanding shares:

`abs(change_in_shares) / total_outstanding_shares > 0.01`

- Positive change: buy (green section)
- Negative change: sell (red section)
- Only base share tickers without trailing digits are included; numbered variants such as `وخاور۲` and `چاپ۳` are excluded.
- Fund names are resolved to their official ticker symbols; unresolved fund tickers are omitted rather than guessed.
- No symbols are merged or aggregated.
- A Telegram Excel workbook is sent with buys in columns A:E, an empty separator column F, and sells in columns G:K. Each side is independently sorted by estimated billion-toman value from highest to lowest.
- Estimated amount: absolute share change × closing price, converted from rial to billion toman.

The amount is an estimate based on the closing price, not the actual execution price of each transaction.

## Data limitations

The current source is TSETMC's daily major-shareholder change export. It does **not** contain every shareholder: it is limited to shareholders represented in TSETMC's major-holder data. The report therefore cannot claim to cover a fund's complete portfolio or purchases below the major-holder reporting coverage. The job fails rather than publishing a report if issuer share count or closing price cannot be verified.

Fund categories are inferred from the shareholder name containing the relevant Persian category word (اهرمی، بخشی، سهامی); names that do not include one of these labels may not be classified.

## GitHub Actions setup

1. In repository **Settings → Secrets and variables → Actions**, add repository secret `TELEGRAM_TOKEN` with the bot token.
2. Add the bot as an administrator of channel `@FUNDMRM` with permission to post messages.
3. Run **Actions → Daily fund ownership report → Run workflow** once to test. The scheduled job runs at 08:00 Tehran time on Saturday through Wednesday.

The channel is configured as `@FUNDMRM` by default. To override it, define an Actions environment variable named `CHAT_ID`.

Never commit the Telegram token to the repository.
