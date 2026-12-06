# Reading documents with AI

The Add page reads a chosen invoice or receipt with built-in rules. When those rules leave the **date**, **amount**,
**vendor**, **category** or, for a fuel receipt, the **time**, **litres** or **price per litre** blank, GarageBooks
can ask an LLM for just those fields. It is off unless you turn it on, and today the provider is Google Gemini.

## What is sent, and what is believed

- **Only the text read from the document**, never the file or the photo, and only for the fields still blank.
- **Taken out first:** lines with card, terminal and approval codes (ARQC, AID, TID, MID, RRN, approval code and
  the like), masked card numbers, any run of nine or more digits (card, account, phone and ABN numbers), long codes
  and email addresses.
- **Checked before it is used:** a figure (amount, litres, price, odometer) only if it is printed in the document's
  text; litres and price only if they multiply out to the amount; a date only if it isn't in the future; a category
  only if it is one of yours. Anything else is dropped, and the field stays blank for you.
- **Never replaces** a field the built-in rules read.
- **Shown apart:** the box under the file names what the AI read ("Read by Gemini (marked): amount, date"), and
  those fields are outlined until you edit them. Check them before saving.

Importing from storage or Outlook doesn't use it yet.

## Turning it on

1. Get an API key from [Google AI Studio](https://aistudio.google.com/apikey).
2. GarageBooks keeps the key encrypted with `GARAGEBOOKS_ENCRYPTION_KEY` (the one OneDrive and Tesla use). Without
   it the card says so and nothing is sent. See [OneDrive uploads](onedrive.md) for how to make one.
3. On **Settings → Reading documents with AI**, choose **Google Gemini**, paste the key and save. The key is never
   shown again; leave the field blank to keep it, or tick **Remove the saved key** to turn reading with AI off.
4. Press **Test the key**. It asks Google which models the key can use (no document is sent), and says whether the
   chosen model is one of them. The default, `gemini-flash-latest`, follows Google's latest Flash model; pick another
   from the list if you prefer.

<!-- screenshot: settings-ai - The Settings page's Reading documents with AI card, turned on, after a test -->

## Privacy and cost

On Gemini's **free tier**, Google may use what is sent to improve its products, and people may read it
([Gemini API terms](https://ai.google.dev/gemini-api/terms)). A key from a Google Cloud project with billing turned on
is not used that way. The redaction above is there for either. A receipt's text is a few hundred tokens, so paid use
costs a fraction of a cent per document, and the free tier's few requests a minute are plenty for the Add page.

When Gemini refuses (a wrong key, the quota used up, the model unknown) or can't be reached, the form keeps what the
rules read and the box says why. The app's log notes each request's fields and time, never the text or the key.
