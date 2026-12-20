def test_change_model_button_saves_selected_model():
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[3]
        / 'changedetectionio'
        / 'blueprint'
        / 'settings'
        / 'llm'
        / 'templates'
        / 'llm-settings_llm.html'
    ).read_text()
    label = source.index("{{ _('Change model') }}")
    start = source.rfind('<button', 0, label)
    end = source.index('</button>', label)
    button = source[start:end]
    assert 'type="submit"' in button
    assert 'field.focus()' not in button
