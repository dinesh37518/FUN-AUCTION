from functools import lru_cache
import io
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.schemas.arena import (
    AuctionWideReportResponse,
    DataQualitySummary,
    FranchisePurseReportResponse,
    FranchiseSquadReportResponse,
)
from app.services.reports_export import safe_filename_part

_FONTS_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"

_COLOR_DARK_BG = colors.HexColor("#090B10")
_COLOR_DARK_PANEL = colors.HexColor("#121722")
_COLOR_GOLD = colors.HexColor("#D7AD55")
_COLOR_GOLD_LIGHT = colors.HexColor("#FBF5E6")
_COLOR_BORDER = colors.HexColor("#CBD5E1")
_COLOR_ROW_ALT = colors.HexColor("#F8FAFC")
_COLOR_TEXT = colors.HexColor("#0F172A")
_COLOR_MUTED = colors.HexColor("#475569")
_COLOR_RED_BG = colors.HexColor("#FEE2E2")
_COLOR_RED_TXT = colors.HexColor("#991B1B")
_COLOR_GREEN_BG = colors.HexColor("#DCFCE7")
_COLOR_GREEN_TXT = colors.HexColor("#166534")
_COLOR_AMBER_BG = colors.HexColor("#FEF3C7")
_COLOR_AMBER_TXT = colors.HexColor("#92400E")


@lru_cache(maxsize=1)
def ensure_arena_unicode_fonts() -> tuple[str, str]:
    """Register bundled redistributable DejaVu TTF fonts supporting U+20B9 (₹)."""
    sans_path = _FONTS_DIR / "DejaVuSans.ttf"
    mono_path = _FONTS_DIR / "DejaVuSansMono.ttf"
    mono_bold_path = _FONTS_DIR / "DejaVuSansMono-Bold.ttf"

    for p in (sans_path, mono_path, mono_bold_path):
        if not p.exists():
            raise RuntimeError(f"Bundled PDF Unicode font missing: {p}")

    registered = set(pdfmetrics.getRegisteredFontNames())
    if "ArenaSans" not in registered:
        pdfmetrics.registerFont(TTFont("ArenaSans", str(sans_path)))
    if "ArenaMono" not in registered:
        pdfmetrics.registerFont(TTFont("ArenaMono", str(mono_path)))
    if "ArenaMonoBold" not in registered:
        pdfmetrics.registerFont(TTFont("ArenaMonoBold", str(mono_bold_path)))

    registerFontFamily(
        "ArenaSans",
        normal="ArenaSans",
        bold="ArenaMonoBold",
        italic="ArenaSans",
        boldItalic="ArenaMonoBold",
    )
    return "ArenaSans", "ArenaMonoBold"


def format_inr_crores(amount_inr: int | None) -> str:
    if amount_inr is None:
        return "—"
    sign = "-" if amount_inr < 0 else ""
    crores = abs(amount_inr) / 10_000_000
    return f"{sign}₹{crores:,.2f} Cr"


def format_inr_exact(amount_inr: int | None) -> str:
    if amount_inr is None:
        return "—"
    sign = "-" if amount_inr < 0 else ""
    return f"{sign}₹{abs(amount_inr):,}"


class _ArenaNumberedCanvas(canvas.Canvas):
    """Custom canvas adding dark/gold IPL Auction Arena branding and Page X of Y footer."""

    def __init__(self, *args, header_title: str = "", header_meta: str = "", generated_label: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []
        self._header_title = header_title
        self._header_meta = header_meta
        self._generated_label = generated_label

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_chrome(num_pages)
            super().showPage()
        super().save()

    def _draw_chrome(self, total_pages: int) -> None:
        font_regular, font_bold = ensure_arena_unicode_fonts()
        width, height = A4
        self.saveState()

        # Top dark/gold header band
        band_h = 20 * mm
        self.setFillColor(_COLOR_DARK_BG)
        self.rect(0, height - band_h, width, band_h, stroke=0, fill=1)
        self.setStrokeColor(_COLOR_GOLD)
        self.setLineWidth(1.5)
        self.line(0, height - band_h, width, height - band_h)

        self.setFillColor(_COLOR_GOLD)
        self.setFont(font_bold, 11)
        self.drawString(14 * mm, height - 9 * mm, "IPL AUCTION ARENA")
        self.setFillColor(colors.white)
        self.setFont(font_regular, 9)
        self.drawString(14 * mm, height - 15 * mm, self._header_title)

        self.setFillColor(_COLOR_GOLD)
        self.setFont(font_regular, 8)
        self.drawRightString(width - 14 * mm, height - 10 * mm, self._header_meta)
        self.setFillColor(colors.HexColor("#CBD5E1"))
        self.drawRightString(width - 14 * mm, height - 15 * mm, self._generated_label)

        # Bottom footer
        self.setStrokeColor(_COLOR_GOLD)
        self.setLineWidth(0.75)
        self.line(14 * mm, 13 * mm, width - 14 * mm, 13 * mm)
        self.setFillColor(_COLOR_MUTED)
        self.setFont(font_regular, 7.5)
        self.drawString(
            14 * mm,
            8.5 * mm,
            "Simulation Report · Historical Context Separated · Verified/Unverified Status Explicit",
        )
        self.drawRightString(
            width - 14 * mm,
            8.5 * mm,
            f"Page {self._pageNumber} of {total_pages}",
        )
        self.restoreState()


def _build_styles() -> dict[str, ParagraphStyle]:
    font_regular, font_bold = ensure_arena_unicode_fonts()
    base = getSampleStyleSheet()
    return {
        "h1": ParagraphStyle(
            "ArenaH1",
            parent=base["Normal"],
            fontName=font_bold,
            fontSize=12,
            leading=15,
            textColor=_COLOR_TEXT,
            spaceAfter=4,
        ),
        "h2": ParagraphStyle(
            "ArenaH2",
            parent=base["Normal"],
            fontName=font_bold,
            fontSize=9.5,
            leading=13,
            textColor=_COLOR_DARK_PANEL,
            spaceBefore=6,
            spaceAfter=4,
        ),
        "body": ParagraphStyle(
            "ArenaBody",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=8,
            leading=11,
            textColor=_COLOR_TEXT,
        ),
        "small": ParagraphStyle(
            "ArenaSmall",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=7.2,
            leading=9.5,
            textColor=_COLOR_TEXT,
        ),
        "th": ParagraphStyle(
            "ArenaTh",
            parent=base["Normal"],
            fontName=font_bold,
            fontSize=7.5,
            leading=9.5,
            textColor=_COLOR_GOLD,
        ),
        "alert_red": ParagraphStyle(
            "ArenaAlertRed",
            parent=base["Normal"],
            fontName=font_bold,
            fontSize=8.5,
            leading=11.5,
            textColor=_COLOR_RED_TXT,
        ),
        "alert_green": ParagraphStyle(
            "ArenaAlertGreen",
            parent=base["Normal"],
            fontName=font_bold,
            fontSize=8.5,
            leading=11.5,
            textColor=_COLOR_GREEN_TXT,
        ),
        "alert_amber": ParagraphStyle(
            "ArenaAlertAmber",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=7.8,
            leading=10.5,
            textColor=_COLOR_AMBER_TXT,
        ),
    }


def _p(text_val: object, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(str(text_val if text_val is not None else "—")), style)


def _styled_table(
    data: list[list],
    col_widths: list[float],
    *,
    repeat_rows: int = 1,
    header_bg: colors.Color = _COLOR_DARK_PANEL,
) -> Table:
    tbl = Table(data, colWidths=col_widths, repeatRows=repeat_rows)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), header_bg),
                ("TEXTCOLOR", (0, 0), (-1, 0), _COLOR_GOLD),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, _COLOR_ROW_ALT]),
                ("GRID", (0, 0), (-1, -1), 0.35, _COLOR_BORDER),
                ("LINEBELOW", (0, 0), (-1, 0), 1.0, _COLOR_GOLD),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return tbl


def _banner_box(text_val: str, style: ParagraphStyle, bg: colors.Color, border: colors.Color) -> Table:
    tbl = Table([[_p(text_val, style)]], colWidths=[182 * mm])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), bg),
                ("BOX", (0, 0), (-1, -1), 0.8, border),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    return tbl


def _append_data_quality_section(
    story: list, quality: DataQualitySummary, styles: dict[str, ParagraphStyle]
) -> None:
    story.append(Spacer(1, 5 * mm))
    story.append(_p("DATA QUALITY & COMPLETENESS AUDIT", styles["h2"]))
    summary_rows = [
        [
            _p("Verified", styles["th"]),
            _p("Partially Verified", styles["th"]),
            _p("Unverified / Missing", styles["th"]),
            _p("Unverified Nat.", styles["th"]),
            _p("Unverified Role", styles["th"]),
        ],
        [
            _p(quality.verified_records, styles["body"]),
            _p(quality.partially_verified_records, styles["body"]),
            _p(quality.unverified_or_missing_records, styles["body"]),
            _p(quality.unverified_nationality_count, styles["body"]),
            _p(quality.unverified_role_count, styles["body"]),
        ],
    ]
    story.append(_styled_table(summary_rows, [36.4 * mm] * 5))
    if quality.notes:
        story.append(Spacer(1, 2.5 * mm))
        for note in quality.notes:
            story.append(_p(f"• {note}", styles["small"]))


def _render_pdf_bytes(
    story: list,
    *,
    header_title: str,
    header_meta: str,
    generated_label: str,
) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=25 * mm,
        bottomMargin=18 * mm,
        title=header_title,
    )
    doc.build(
        story,
        canvasmaker=lambda *args, **kwargs: _ArenaNumberedCanvas(
            *args,
            header_title=header_title,
            header_meta=header_meta,
            generated_label=generated_label,
            **kwargs,
        ),
    )
    return buf.getvalue()


def render_franchise_squad_pdf(report: FranchiseSquadReportResponse) -> tuple[bytes, str]:
    """Generate dark/gold multi-page Unicode PDF report for a franchise's squad."""
    styles = _build_styles()
    gen_label = report.generated_at.strftime("Generated %Y-%m-%d %H:%M UTC")
    story: list = []

    story.append(
        _p(
            f"Franchise Squad Report — {report.franchise.name} ({report.franchise.code})",
            styles["h1"],
        )
    )
    meta_rows = [
        [
            _p("Room / Status", styles["th"]),
            _p("Mode & Season", styles["th"]),
            _p("Pinned Rule Profile", styles["th"]),
            _p("Financial & Validation Status", styles["th"]),
        ],
        [
            _p(f"{report.room_code} ({report.room_status})", styles["small"]),
            _p(
                f"{report.mode_display_name}"
                + (f" · Season {report.season_year}" if report.season_year else ""),
                styles["small"],
            ),
            _p(
                f"{report.rule_profile_name} v{report.rule_profile_version} ({report.rule_profile_status})",
                styles["small"],
            ),
            _p(
                f"Ledger: {report.financial_status} | Rules: {'VALID' if report.validation.valid else 'INVALID'}",
                styles["small"],
            ),
        ],
    ]
    story.append(_styled_table(meta_rows, [38 * mm, 48 * mm, 52 * mm, 44 * mm]))
    story.append(Spacer(1, 3 * mm))

    comp = report.summary.composition
    purse = report.summary.purse_summary
    kpi_rows = [
        [
            _p("Squad Size", styles["th"]),
            _p("Retained / Auction / RTM", styles["th"]),
            _p("Dom / OS / Unverified", styles["th"]),
            _p("Remaining Purse", styles["th"]),
            _p("Total Spent", styles["th"]),
        ],
        [
            _p(
                f"{comp.total_players} (Min {report.validation.min_squad_size} / Max {report.validation.max_squad_size})",
                styles["body"],
            ),
            _p(
                f"{comp.retained_count} / {comp.auction_purchased_count} / {comp.rtm_purchased_count}",
                styles["body"],
            ),
            _p(
                f"{comp.domestic_count} / {comp.overseas_count} / {comp.unverified_nationality_count}",
                styles["body"],
            ),
            _p(f"{format_inr_crores(purse.remaining_purse_inr)}\n({format_inr_exact(purse.remaining_purse_inr)})", styles["small"]),
            _p(f"{format_inr_crores(purse.total_spent_inr)}\n({purse.spending_percentage}%)", styles["small"]),
        ],
    ]
    story.append(_styled_table(kpi_rows, [34 * mm, 36 * mm, 36 * mm, 40 * mm, 36 * mm]))
    story.append(Spacer(1, 4 * mm))

    if report.financial_status != "RECONCILED":
        story.append(
            _banner_box(
                "WARNING: Purse ledger reconciliation failed. Do not treat totals as finalized.",
                styles["alert_red"],
                _COLOR_RED_BG,
                _COLOR_RED_TXT,
            )
        )
        story.append(Spacer(1, 3 * mm))

    story.append(_p(f"FULL SIMULATION SQUAD ROSTER ({len(report.players)} PLAYERS)", styles["h2"]))
    if not report.players:
        story.append(
            _banner_box(
                "No retained players or SOLD auction purchases committed for this franchise.",
                styles["alert_amber"],
                _COLOR_AMBER_BG,
                _COLOR_AMBER_TXT,
            )
        )
    else:
        roster_rows = [
            [
                _p("#", styles["th"]),
                _p("Player Name", styles["th"]),
                _p("Role", styles["th"]),
                _p("Nationality", styles["th"]),
                _p("Acq. Type", styles["th"]),
                _p("Price / Deduction", styles["th"]),
                _p("Status / Historical Context", styles["th"]),
            ]
        ]
        for idx, p in enumerate(report.players, start=1):
            nat_txt = (
                "Nationality not verified"
                if p.is_overseas is None
                else f"{'OS' if p.is_overseas else 'Dom'} ({p.nationality_code})"
            )
            hist_teams = (
                ", ".join(p.historical_context.historical_franchises)
                if p.historical_context.historical_franchises
                else "No hist. team"
            )
            ver_txt = "VERIFIED" if p.attributes_verified else "UNVERIFIED/PARTIAL"
            roster_rows.append(
                [
                    _p(idx, styles["small"]),
                    _p(p.full_name, styles["small"]),
                    _p(p.role_display, styles["small"]),
                    _p(nat_txt, styles["small"]),
                    _p(p.acquisition_type.replace("_", " "), styles["small"]),
                    _p(
                        f"{format_inr_crores(p.acquisition_price_inr)}\n{format_inr_exact(p.acquisition_price_inr)}",
                        styles["small"],
                    ),
                    _p(f"{ver_txt} · Hist: {hist_teams}", styles["small"]),
                ]
            )
        story.append(
            _styled_table(
                roster_rows,
                [9 * mm, 38 * mm, 24 * mm, 26 * mm, 23 * mm, 30 * mm, 32 * mm],
            )
        )

    story.append(Spacer(1, 4 * mm))
    story.append(_p("RULE VALIDATION SUMMARY", styles["h2"]))
    if report.validation.errors:
        story.append(
            _banner_box(
                "Blocking Errors: " + " | ".join(report.validation.errors),
                styles["alert_red"],
                _COLOR_RED_BG,
                _COLOR_RED_TXT,
            )
        )
    else:
        story.append(
            _banner_box(
                "No blocking rule validation errors.",
                styles["alert_green"],
                _COLOR_GREEN_BG,
                _COLOR_GREEN_TXT,
            )
        )
    if report.validation.warnings:
        story.append(Spacer(1, 2 * mm))
        story.append(
            _banner_box(
                "Advisories / Warnings: " + " | ".join(report.validation.warnings),
                styles["alert_amber"],
                _COLOR_AMBER_BG,
                _COLOR_AMBER_TXT,
            )
        )

    _append_data_quality_section(story, report.data_quality, styles)

    pdf_bytes = _render_pdf_bytes(
        story,
        header_title=f"Franchise Squad Report · {report.franchise.code}",
        header_meta=f"Room {report.room_code} · {report.mode_code.upper()}",
        generated_label=gen_label,
    )
    ts = report.generated_at.strftime("%Y%m%dT%H%M%SZ")
    filename = f"ipl-arena-{safe_filename_part(report.room_code)}-{safe_filename_part(report.franchise.code)}-squad-{ts}.pdf"
    return pdf_bytes, filename


def render_franchise_purse_pdf(report: FranchisePurseReportResponse) -> tuple[bytes, str]:
    """Generate dark/gold Unicode PDF report for franchise purse summary & ledger transactions."""
    styles = _build_styles()
    gen_label = report.generated_at.strftime("Generated %Y-%m-%d %H:%M UTC")
    p = report.purse
    story: list = []

    story.append(
        _p(
            f"Franchise Purse & Ledger Report — {p.franchise.name} ({p.franchise.code})",
            styles["h1"],
        )
    )
    if report.reconciliation_warning:
        story.append(
            _banner_box(
                report.reconciliation_warning,
                styles["alert_red"],
                _COLOR_RED_BG,
                _COLOR_RED_TXT,
            )
        )
    else:
        story.append(
            _banner_box(
                f"Financial Status: {report.financial_status} · Room {report.room_code} ({report.room_status})",
                styles["alert_green"],
                _COLOR_GREEN_BG,
                _COLOR_GREEN_TXT,
            )
        )
    story.append(Spacer(1, 4 * mm))

    fin_rows = [
        [
            _p("Initial Purse", styles["th"]),
            _p("Retention Deductions", styles["th"]),
            _p("Auction Spending", styles["th"]),
            _p("Refunds / Adj.", styles["th"]),
            _p("Remaining Purse", styles["th"]),
        ],
        [
            _p(f"{format_inr_crores(p.initial_purse_inr)}\n{format_inr_exact(p.initial_purse_inr)}", styles["small"]),
            _p(f"{format_inr_crores(p.retention_deductions_inr)}\n{format_inr_exact(p.retention_deductions_inr)}", styles["small"]),
            _p(f"{format_inr_crores(p.auction_spending_inr)}\n{format_inr_exact(p.auction_spending_inr)}", styles["small"]),
            _p(
                f"Ref: {format_inr_crores(p.refunds_inr)}\nAdj: {format_inr_crores(p.adjustments_inr)}",
                styles["small"],
            ),
            _p(
                f"{format_inr_crores(p.remaining_purse_inr)}\n({p.spending_percentage}% spent)",
                styles["small"],
            ),
        ],
    ]
    story.append(_styled_table(fin_rows, [36.4 * mm] * 5))
    story.append(Spacer(1, 4 * mm))

    story.append(_p(f"CHRONOLOGICAL PURSE LEDGER ({report.transaction_count} TRANSACTIONS)", styles["h2"]))
    if not report.transactions:
        story.append(
            _banner_box(
                "No FranchisePurseLedger transactions recorded yet.",
                styles["alert_amber"],
                _COLOR_AMBER_BG,
                _COLOR_AMBER_TXT,
            )
        )
    else:
        tx_rows = [
            [
                _p("#", styles["th"]),
                _p("Type", styles["th"]),
                _p("Player", styles["th"]),
                _p("Description", styles["th"]),
                _p("Amount", styles["th"]),
                _p("Balance After", styles["th"]),
                _p("Timestamp (UTC)", styles["th"]),
            ]
        ]
        for idx, tx in enumerate(report.transactions, start=1):
            tx_rows.append(
                [
                    _p(idx, styles["small"]),
                    _p(tx.category_label, styles["small"]),
                    _p(tx.player_name or "—", styles["small"]),
                    _p(tx.description, styles["small"]),
                    _p(
                        f"{format_inr_crores(tx.amount_inr)}\n{format_inr_exact(tx.amount_inr)}",
                        styles["small"],
                    ),
                    _p(format_inr_crores(tx.balance_after_inr), styles["small"]),
                    _p(tx.created_at.strftime("%Y-%m-%d %H:%M"), styles["small"]),
                ]
            )
        story.append(
            _styled_table(
                tx_rows,
                [8 * mm, 28 * mm, 28 * mm, 44 * mm, 27 * mm, 24 * mm, 23 * mm],
            )
        )

    _append_data_quality_section(story, report.data_quality, styles)

    pdf_bytes = _render_pdf_bytes(
        story,
        header_title=f"Franchise Purse Report · {p.franchise.code}",
        header_meta=f"Room {report.room_code} · {report.financial_status}",
        generated_label=gen_label,
    )
    ts = report.generated_at.strftime("%Y%m%dT%H%M%SZ")
    filename = f"ipl-arena-{safe_filename_part(report.room_code)}-{safe_filename_part(p.franchise.code)}-purse-{ts}.pdf"
    return pdf_bytes, filename


def render_auction_wide_pdf(report: AuctionWideReportResponse) -> tuple[bytes, str]:
    """Generate dark/gold multi-page Unicode PDF report for the complete auction room."""
    styles = _build_styles()
    gen_label = report.generated_at.strftime("Generated %Y-%m-%d %H:%M UTC")
    act = report.activity
    story: list = []

    story.append(_p(f"Auction Room Summary Report — {report.room_name} ({report.room_code})", styles["h1"]))
    if report.reconciliation_warning:
        story.append(
            _banner_box(
                report.reconciliation_warning,
                styles["alert_red"],
                _COLOR_RED_BG,
                _COLOR_RED_TXT,
            )
        )
        story.append(Spacer(1, 3 * mm))

    cfg_rows = [
        [
            _p("Room Lifecycle", styles["th"]),
            _p("Mode & Season", styles["th"]),
            _p("Pinned Rule Profile", styles["th"]),
            _p("Activity Totals", styles["th"]),
        ],
        [
            _p(f"Status: {report.room_status}\nPrivate: {report.is_private}", styles["small"]),
            _p(
                f"{report.mode_display_name}"
                + (f"\nSeason: {report.season_year}" if report.season_year else ""),
                styles["small"],
            ),
            _p(
                f"{report.rule_profile_name} v{report.rule_profile_version}\nStatus: {report.rule_profile_status}",
                styles["small"],
            ),
            _p(
                f"Lots: {act.total_lots_generated} (Sold {act.sold_lots}, Unsold {act.unsold_lots}, Withdrawn {act.withdrawn_lots}, Pending {act.pending_lots})\nBids: {act.accepted_bids} Accepted / {act.rejected_bids} Rejected",
                styles["small"],
            ),
        ],
    ]
    story.append(_styled_table(cfg_rows, [32 * mm, 44 * mm, 48 * mm, 58 * mm]))
    story.append(Spacer(1, 4 * mm))

    story.append(
        _p(
            f"PARTICIPATING FRANCHISES ({len(report.participating_franchises)} FRANCHISES)",
            styles["h2"],
        )
    )
    fr_rows = [
        [
            _p("Franchise", styles["th"]),
            _p("Squad (Ret/Auc/RTM)", styles["th"]),
            _p("Dom / OS / Unv", styles["th"]),
            _p("Total Spent", styles["th"]),
            _p("Remaining Purse", styles["th"]),
            _p("Ledger", styles["th"]),
        ]
    ]
    for fr in report.participating_franchises:
        fr_rows.append(
            [
                _p(f"{fr.franchise.code} — {fr.franchise.name}", styles["small"]),
                _p(
                    f"{fr.squad_size} ({fr.retained_count}/{fr.auction_purchased_count}/{fr.rtm_purchased_count})",
                    styles["small"],
                ),
                _p(
                    f"{fr.domestic_count} / {fr.overseas_count} / {fr.unverified_nationality_count}",
                    styles["small"],
                ),
                _p(f"{format_inr_crores(fr.total_spent_inr)} ({fr.spending_percentage}%)", styles["small"]),
                _p(format_inr_crores(fr.remaining_purse_inr), styles["small"]),
                _p("OK" if fr.ledger_reconciled else "FAILED", styles["small"]),
            ]
        )
    story.append(
        _styled_table(fr_rows, [46 * mm, 34 * mm, 26 * mm, 32 * mm, 28 * mm, 16 * mm])
    )
    story.append(Spacer(1, 4 * mm))

    story.append(_p(f"SOLD PLAYERS SUMMARY ({len(report.sold_players)} PLAYERS)", styles["h2"]))
    if not report.sold_players:
        story.append(
            _banner_box(
                "No lots have closed as SOLD in this room yet.",
                styles["alert_amber"],
                _COLOR_AMBER_BG,
                _COLOR_AMBER_TXT,
            )
        )
    else:
        sold_rows = [
            [
                _p("Lot #", styles["th"]),
                _p("Player", styles["th"]),
                _p("Role / Nat.", styles["th"]),
                _p("Buyer", styles["th"]),
                _p("Acq.", styles["th"]),
                _p("Base Price", styles["th"]),
                _p("Sold Price", styles["th"]),
            ]
        ]
        for sp in report.sold_players:
            sold_rows.append(
                [
                    _p(sp.sequence_number, styles["small"]),
                    _p(sp.full_name, styles["small"]),
                    _p(f"{sp.role_display} / {sp.nationality_code or 'Unverified'}", styles["small"]),
                    _p(sp.winning_franchise.code, styles["small"]),
                    _p(sp.acquisition_type.replace("_", " "), styles["small"]),
                    _p(format_inr_crores(sp.base_price_inr), styles["small"]),
                    _p(
                        f"{format_inr_crores(sp.sold_price_inr)}\n{format_inr_exact(sp.sold_price_inr)}",
                        styles["small"],
                    ),
                ]
            )
        story.append(
            _styled_table(sold_rows, [12 * mm, 42 * mm, 32 * mm, 16 * mm, 24 * mm, 25 * mm, 31 * mm])
        )

    story.append(Spacer(1, 4 * mm))
    story.append(_p(f"COMPLETE ROOM LOT LOG ({len(report.all_lots)} LOTS)", styles["h2"]))
    if not report.all_lots:
        story.append(
            _banner_box(
                "No auction lots generated in this room yet.",
                styles["alert_amber"],
                _COLOR_AMBER_BG,
                _COLOR_AMBER_TXT,
            )
        )
    else:
        lot_rows = [
            [
                _p("Lot #", styles["th"]),
                _p("Player Name", styles["th"]),
                _p("Status", styles["th"]),
                _p("Winner", styles["th"]),
                _p("Sold / Base Price", styles["th"]),
                _p("Accepted Bids", styles["th"]),
                _p("Source Status", styles["th"]),
            ]
        ]
        for lt in report.all_lots:
            price_str = (
                format_inr_crores(lt.sold_price_inr)
                if lt.sold_price_inr is not None
                else f"Base {format_inr_crores(lt.base_price_inr)}"
            )
            lot_rows.append(
                [
                    _p(lt.sequence_number, styles["small"]),
                    _p(lt.full_name, styles["small"]),
                    _p(lt.lot_status, styles["small"]),
                    _p(lt.winning_franchise_code or "—", styles["small"]),
                    _p(price_str, styles["small"]),
                    _p(lt.accepted_bid_count, styles["small"]),
                    _p(lt.source_status or ("VERIFIED" if lt.attributes_verified else "PARTIAL"), styles["small"]),
                ]
            )
        story.append(
            _styled_table(lot_rows, [12 * mm, 48 * mm, 22 * mm, 18 * mm, 32 * mm, 22 * mm, 28 * mm])
        )

    _append_data_quality_section(story, report.data_quality, styles)

    pdf_bytes = _render_pdf_bytes(
        story,
        header_title=f"Auction Room Summary · {report.room_code}",
        header_meta=f"{report.mode_code.upper()} · {report.room_status}",
        generated_label=gen_label,
    )
    ts = report.generated_at.strftime("%Y%m%dT%H%M%SZ")
    filename = f"ipl-arena-{safe_filename_part(report.room_code)}-auction-{ts}.pdf"
    return pdf_bytes, filename
