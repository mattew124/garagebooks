"""An invented PDF form for the declaration tests: text fields, a tick box and signature fields, drawn with pikepdf."""

import io

import pikepdf

# name -> what the blank form already holds
TEXT_FIELDS = {"Start date": "", "Start km": "", "End date": "", "End km": "", "Signed on": "", "Customer": "AB12345",
               "Comment": "Kept as it is"}
SIGNATURES = ("Signature1",)


def form(text=TEXT_FIELDS, signatures=SIGNATURES, tick=True):
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                BaseFont=pikepdf.Name.Helvetica))
    widgets = []

    def widget(name, kind, top, **extra):
        found = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget, FT=pikepdf.Name(kind), T=pikepdf.String(name),
            Rect=[50, top - 30, 300, top], F=4, P=page.obj, **extra))
        widgets.append(found)

    top = 800
    for name, value in text.items():
        widget(name, "/Tx", top, V=pikepdf.String(value), DA=pikepdf.String("/Helv 10 Tf 0 g"))
        top -= 40
    if tick:
        widget("Agreed", "/Btn", top, V=pikepdf.Name.Yes, AS=pikepdf.Name.Yes)
        top -= 40
    for name in signatures:
        widget(name, "/Sig", top)
        top -= 40
    page.obj.Annots = pikepdf.Array(widgets)
    pdf.Root.AcroForm = pdf.make_indirect(pikepdf.Dictionary(
        Fields=pikepdf.Array(widgets), DA=pikepdf.String("/Helv 10 Tf 0 g"),
        DR=pikepdf.Dictionary(Font=pikepdf.Dictionary(Helv=font))))
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()
