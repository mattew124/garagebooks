"""An invented PDF form for the declaration tests, drawn with pikepdf: text fields with words printed beside them, a
ticked box, an option group and signature fields."""

import io

import pikepdf

# name -> what the blank form already holds
TEXT_FIELDS = {"Start date": "", "Start km": "", "End date": "", "End km": "", "Signed on": "", "Customer": "AB12345",
               "Comment": "Kept as it is"}
SIGNATURES = ("Signature1",)
# option group name -> (printed question, {state: printed words})
CHOICES = {"Use": ("Vehicle use", {"0": "Business only", "1": "Private and business"})}


def form(text=TEXT_FIELDS, signatures=SIGNATURES, tick=True, labels=None, choices=None):
    """`labels` is {field name: the words printed to its left} (by default the name itself)."""
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                BaseFont=pikepdf.Name.Helvetica))
    widgets, fields, words = [], [], []

    def say(string, x, y):
        escaped = string.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        words.append(f"BT /F1 10 Tf {x} {y} Td ({escaped}) Tj ET")

    def widget(rect, **extra):
        found = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget,
                                                     Rect=rect, F=4, P=page.obj, **extra))
        widgets.append(found)
        return found

    def appearances(*states):
        blank = pdf.make_stream(b"", Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Form, BBox=[0, 0, 16, 16])
        return pikepdf.Dictionary(N=pikepdf.Dictionary({f"/{s}": blank for s in states}))

    top = 800
    for name, value in text.items():
        say((labels or {}).get(name, name), 50, top - 24)
        fields.append(widget([200, top - 30, 400, top], FT=pikepdf.Name.Tx, T=pikepdf.String(name),
                             V=pikepdf.String(value), DA=pikepdf.String("/F1 10 Tf 0 g")))
        top -= 40
    if tick:
        say("I agree", 74, top - 13)
        fields.append(widget([50, top - 16, 66, top], FT=pikepdf.Name.Btn, T=pikepdf.String("Agreed"),
                             V=pikepdf.Name.Yes, AS=pikepdf.Name.Yes, AP=appearances("Yes", "Off")))
        top -= 40
    for name, (question, states) in (choices or {}).items():
        say(question, 50, top - 13)
        group = pdf.make_indirect(pikepdf.Dictionary(FT=pikepdf.Name.Btn, T=pikepdf.String(name), Ff=1 << 15,
                                                     V=pikepdf.Name.Off))
        kids, left = [], 200
        for state, caption in states.items():
            say(caption, left + 20, top - 13)
            kids.append(widget([left, top - 16, left + 16, top], Parent=group, AS=pikepdf.Name.Off,
                               AP=appearances(state, "Off")))
            left += 160
        group.Kids = pikepdf.Array(kids)
        fields.append(group)
        top -= 40
    for name in signatures:
        fields.append(widget([50, top - 30, 300, top], FT=pikepdf.Name.Sig, T=pikepdf.String(name)))
        top -= 40
    page.obj.Annots = pikepdf.Array(widgets)
    page.obj.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    page.obj.Contents = pdf.make_stream("\n".join(words).encode("latin-1"))
    pdf.Root.AcroForm = pdf.make_indirect(pikepdf.Dictionary(
        Fields=pikepdf.Array(fields), DA=pikepdf.String("/F1 10 Tf 0 g"),
        DR=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))))
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()
