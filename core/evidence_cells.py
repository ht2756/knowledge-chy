"""Columns approved for redacted timeline and evidence displays."""

HIGHLIGHT_CELL_COLS = ['K', 'AD', 'W', 'AO', 'H', 'AH', 'AF', 'C']
CONTEXT_CELL_COLS = ['P', 'I', 'R', 'O', 'AK', 'BE', 'M', 'L', 'BH', 'BS', 'BR']
PUBLIC_COLUMNS = frozenset(HIGHLIGHT_CELL_COLS + CONTEXT_CELL_COLS)


def is_safe_excel_cell(col_letter: str, header: str | None) -> bool:
    label = (header or '').strip().lower()
    return ((col_letter or '').strip().upper() in PUBLIC_COLUMNS and label != 'id'
            and not any(word in label for word in ('幢id', '唯一标记', '建委', '机构', '地址',
                '坐落', '姓名', '电话', 'coord', '坐标', '经度', '纬度')))
