# Reading documents with AI

The Add page reads a chosen invoice or receipt with built-in rules. When those rules leave the **date**, **amount**,
**vendor**, **category** or, for a fuel receipt, the **time**, **litres**, **price per litre**, **fuel type** or **odometer** blank, GarageBooks
can ask an LLM for just those fields. It is off unless you turn it on, and today the provider is Google Gemini.

## What is sent, and what is believed

- **Only the text read from the document**, and only for the fields still blank. The file or photo itself is sent only
  if you tick the photo option (see below).
- **Taken out first:** lines with card, terminal and approval codes (ARQC, AID, TID, MID, RRN, approval code and
  the like), masked card numbers, any run of nine or more digits (card, account, phone and ABN numbers), long codes
  and email addresses.
- **Checked before it is used:** a figure (amount, litres, price, odometer) only if it is printed in the document's
  text; litres and price only if they multiply out to the amount (a litres or price figure alone, with nothing to check it against, is kept); a fuel type only if it is one in your list; a date only if it isn't in the future; a category
  only if it is one of yours. Anything else is dropped, and the field stays blank for you.
- **Never replaces** a field the built-in rules read.
- **Shown apart:** the box under the file names what the AI read ("Read by Gemini (marked): amount, date"), and
  those fields are outlined until you edit them. Check them before saving.

Importing from storage or Outlook doesn't use it yet.

## Sending the photo too

OCR rarely reads everything on a photo: a small or blurred one can leave it nothing, and even a clear one misses the fuel
type or a handwritten odometer. Tick **Also send the photo** and, whenever a photo you add leaves a field blank,
GarageBooks sends the photo itself to Gemini (shrunk to 1600 px on its longest side, upright, as a JPEG) and asks for
the blank fields.

- **Off by default.** A picture can't have card or account numbers taken out of it the way text can, so this is your
  choice to make.
- **Once per photo.** Choosing the same photo again, or switching **Use the photo as taken** on or off, reuses the
  first answer and sends nothing.
- **Checked as far as a photo allows.** The printed-figure check needs text, so it is skipped; the other checks
  (litres times price must equal the amount, a date not in the future, a category of yours) still apply, and every
  field it fills is outlined for you to check.
- **A photo is never sent** when every field is read (a fuel receipt always lacks an odometer unless it printed one), or for a PDF.

## Turning it on

1. Get an API key from [Google AI Studio](https://aistudio.google.com/apikey).
2. GarageBooks keeps the key encrypted with `GARAGEBOOKS_ENCRYPTION_KEY` (the one OneDrive and Tesla use). Without
   it the card says so and nothing is sent. See [OneDrive uploads](onedrive.md) for how to make one.
3. On **Settings → Reading with AI**, choose **Google Gemini**, paste the key and save. The key is never
   shown again; leave the field blank to keep it, or tick **Remove the saved key** to turn reading with AI off.
4. Press **Test the key**. It asks Google which models the key can use (no document is sent), and says whether the
   chosen model is one of them. The default, `gemini-3.5-flash-lite`, is a small, fast model that suits the free tier and reads a photo in a
   couple of seconds; pick another from the list if you prefer. The `-latest` models can be slow or busy.

<!-- screenshot: settings-ai - The Settings page's Reading documents with AI card, turned on, after a test -->

## Staying inside a free tier

Every request to Gemini, text or photo, counts against **Most requests a day** (20 unless you change it, 1 to 1000).
Once it is reached nothing more is sent until the next day, and the box under the file says so. After Google answers
that its own quota is used up, nothing is sent for about 15 minutes. Google's free limits vary by model and change,
so set the number to fit what Google AI Studio shows for your key.

## Privacy and cost

On Gemini's **free tier**, Google may use what is sent to improve its products, and people may read it
([Gemini API terms](https://ai.google.dev/gemini-api/terms)). A key from a Google Cloud project with billing turned on
is not used that way. The redaction above is there for either. A receipt's text is a few hundred tokens, so paid use
costs a fraction of a cent per document, and the free tier's few requests a minute are plenty for the Add page. A photo costs about
1,400 tokens.

When Gemini refuses (a wrong key, the quota used up, the model unknown) or can't be reached, the form keeps what the
rules read and the box says why. The app's log notes each request's fields and time, never the text or the key.

## The station's name and address

On a fuel receipt the AI is also asked for the station's **street address** (when the rules didn't read one), so
its map point can be searched for, and for the station's **brand only**: "Liberty Exampleton" becomes "Liberty",
and the suburb of the address is taken off the end of any other name, so each station's fill-ups group together.
The address is used for the lookup only and isn't shown as an AI-filled field.
