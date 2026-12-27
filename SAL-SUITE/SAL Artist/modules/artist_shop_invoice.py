"""PDF invoices for artist shops. Stored shop prices and adjustments are gross."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image as PDFImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ZERO = Decimal("0.00")
INK = colors.HexColor("#14213a")
MUTED = colors.HexColor("#526078")
LINE = colors.HexColor("#dce4ef")


def money(value):
    return Decimal(value or 0).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def amount(value):
    return f"{money(value):.2f}".replace(".", ",") + " €"


def net(gross, rate):
    return money(gross / (1 + rate / 100)) if rate is not None else money(gross)


def rate_label(rate):
    return f"{rate:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " %"


@dataclass(frozen=True)
class InvoiceLine:
    title: str
    description: str
    quantity: int
    unit_price: Decimal
    image: bytes | None = None

    @property
    def total(self):
        return money(self.unit_price * self.quantity)


def invoice_pdf(number, date, billing, payment, company, address, contact, bank, note, logo, lines,
                product_rate, shipping, shipping_rate, discount=ZERO, fee=ZERO, fee_name="Zusatzposten",
                fee_rate=None, order_total=None, preview=False, show_images=True, show_description=True):
    output = BytesIO()
    normal = ParagraphStyle("invoice", fontName="Helvetica", fontSize=9, leading=12, textColor=INK, splitLongWords=True)
    small = ParagraphStyle("small", parent=normal, fontSize=8, leading=10, textColor=MUTED)
    bold = ParagraphStyle("bold", parent=normal, fontName="Helvetica-Bold")
    heading = ParagraphStyle("heading", parent=bold, fontSize=26, leading=31)
    right = ParagraphStyle("right", parent=normal, alignment=TA_RIGHT)
    header = ParagraphStyle("header", parent=bold, textColor=colors.white, fontSize=8, leading=10)
    right_header = ParagraphStyle("right-header", parent=header, alignment=TA_RIGHT)

    def p(value, style=normal):
        return Paragraph(escape(str(value or "")).replace("\n", "<br/>"), style)

    def graphic(data, bounds):
        if not data:
            return ""
        try:
            with Image.open(BytesIO(data)) as original:
                image = ImageOps.contain(original.convert("RGBA"), bounds, Image.Resampling.LANCZOS)
                stream = BytesIO()
                image.save(stream, format="PNG")
                stream.seek(0)
                return PDFImage(stream, width=image.width / 2, height=image.height / 2)
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            return ""

    footer = Table([[p(company + "\n" + address, small), p(contact, small), p(bank, small)]],
                   colWidths=[165, 165, 185], style=[
                       ("VALIGN", (0, 0), (-1, -1), "TOP"),
                       ("LINEABOVE", (0, 0), (-1, 0), 0.6, LINE),
                   ])
    _, footer_height = footer.wrap(515, 700)

    def draw_footer(canvas, doc):
        footer.drawOn(canvas, doc.leftMargin, 27)
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(A4[0] - doc.rightMargin, 14, f"Seite {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(output, pagesize=A4, rightMargin=40, leftMargin=40, topMargin=36,
                            bottomMargin=footer_height + 43, title=f"Rechnung {number}", author=company)
    document_title = "Rechnungsvorschau" if preview else "Rechnung"
    intro = Table([[[p(document_title, heading), p(company, bold), p(address, small)],
                    graphic(logo, (230, 120))]],
                  colWidths=[380, 135], style=[("VALIGN", (0, 0), (-1, -1), "TOP"),
                                              ("ALIGN", (1, 0), (1, 0), "RIGHT")])
    customer = Table([[[p("Rechnungsanschrift", bold), p(billing)],
                       [p(f"Rechnungsnummer: {number}"), p(f"Datum: {date}"), p(f"Zahlungsart: {payment}")]]],
                     colWidths=[300, 215], style=[("VALIGN", (0, 0), (-1, -1), "TOP")])

    tax_note = product_rate is None
    price_header = "Einzelpreis" if tax_note else "Netto / Stk."
    rows = [[p("Bild", header), p("Produkt", header), p(price_header, right_header),
             p("MwSt.", right_header), p("Anzahl", right_header), p("Gesamt", right_header)]]
    for line in lines:
        rows.append([graphic(line.image, (64, 64)),
                     [p(line.title, bold), p(line.description, small)] if line.description and show_description else p(line.title, bold),
                     p(amount(net(line.unit_price, product_rate)), right),
                     p(rate_label(product_rate) if product_rate is not None else "–", right),
                     p(line.quantity, right), p(amount(line.total), right)])
    subtotal = sum((line.total for line in lines), ZERO)
    rows.append(["", p("Warensumme (brutto)", bold), "", "", "", p(amount(subtotal), right)])
    widths = [49, 194, 75, 58, 49, 90]
    if not show_images:
        rows = [row[1:] for row in rows]
        widths = [243, *widths[2:]]
    products = Table(rows, colWidths=widths, repeatRows=1, style=[
        ("BACKGROUND", (0, 0), (-1, 0), INK),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LINEBELOW", (0, 1), (-1, -1), 0.45, LINE),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#edf3ff")),
    ])

    totals = [("Warensumme", subtotal)]
    if discount:
        totals.append(("Gutscheinrabatt", -discount))
    if fee:
        fee_label = f"{fee_name} ({rate_label(fee_rate)} MwSt.)" if fee_rate is not None else fee_name
        totals.append((fee_label, fee))
    shipping_label = f"Versand ({rate_label(shipping_rate)} MwSt.)" if shipping_rate is not None else "Versand"
    totals.append((shipping_label, shipping))
    if shipping and shipping_rate:
        totals.append(("davon MwSt. Versand", shipping - net(shipping, shipping_rate)))
    total = money(order_total) if order_total is not None else subtotal - discount + fee + shipping
    difference = total - (subtotal - discount + fee + shipping)
    if difference:
        totals.append(("Weitere Bestellanpassung", difference))
    if not tax_note:
        taxes = {}
        for gross, rate in ((subtotal - discount, product_rate), (fee, fee_rate), (shipping, shipping_rate)):
            if gross and rate is not None:
                taxes[rate] = taxes.get(rate, ZERO) + gross - net(gross, rate)
        totals.append(("Gesamt netto", total - sum(taxes.values(), ZERO)))
        totals.extend((f"Enthaltene MwSt. ({rate_label(rate)})", value) for rate, value in sorted(taxes.items()))
    totals.append(("Gesamtbetrag", total))
    summary = Table([[p(label, bold if i == len(totals) - 1 else normal), p(amount(value), right)]
                     for i, (label, value) in enumerate(totals)], colWidths=[170, 95], style=[
                         ("LINEBELOW", (0, 0), (-1, -1), 0.45, LINE),
                         ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#edf3ff")),
                     ])
    summary_area = Table([[p(note, small), summary]], colWidths=[240, 275],
                         style=[("VALIGN", (0, 0), (-1, -1), "TOP")])
    story = [intro, Spacer(1, 14), customer, Spacer(1, 18), products, Spacer(1, 14), summary_area]
    if tax_note:
        story.append(p("Für diese Rechnung ist kein MwSt.-Ausweis hinterlegt.", small))
    doc.build(story, onFirstPage=draw_footer, onLaterPages=draw_footer)
    return output.getvalue()
