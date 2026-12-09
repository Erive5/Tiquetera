from html.parser import HTMLParser


# ---------------------------------------------------------------------------
# Utilidades para inspeccionar el HTML renderizado por estructura (etiquetas,
# atributos, URLs y nombre accesible) en lugar de por clases CSS.
# ---------------------------------------------------------------------------

_ETIQUETAS_VACIAS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}

class _Nodo:
    def __init__(self, tag, attrs, padre):
        self.tag, self.attrs, self.padre = tag, dict(attrs), padre
        self.contenido = []

    def iter(self):
        for item in self.contenido:
            if isinstance(item, _Nodo):
                yield item
                yield from item.iter()

    def buscar(self, tag=None, **attrs):
        return [
            n
            for n in self.iter()
            if (tag is None or n.tag == tag)
            and all(n.attrs.get(k) == v for k, v in attrs.items())
        ]

    def hijos(self, tag=None):
        return [
            n
            for n in self.contenido
            if isinstance(n, _Nodo) and (tag is None or n.tag == tag)
        ]

    def ancestros(self):
        nodo = self.padre
        while nodo is not None:
            yield nodo
            nodo = nodo.padre

    def texto(self, omitir_ocultos=True):
        partes = []
        for item in self.contenido:
            if isinstance(item, _Nodo):
                if not (omitir_ocultos and item.attrs.get("aria-hidden") == "true"):
                    partes.append(item.texto(omitir_ocultos))
            else:
                partes.append(item)
        return " ".join(" ".join(partes).split())

class _ArbolHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.raiz = _Nodo("#document", [], None)
        self._pila = [self.raiz]

    def handle_starttag(self, tag, attrs):
        nodo = _Nodo(tag, attrs, self._pila[-1])
        self._pila[-1].contenido.append(nodo)
        if tag not in _ETIQUETAS_VACIAS:
            self._pila.append(nodo)

    def handle_startendtag(self, tag, attrs):
        self._pila[-1].contenido.append(_Nodo(tag, attrs, self._pila[-1]))

    def handle_endtag(self, tag):
        for i in range(len(self._pila) - 1, 0, -1):
            if self._pila[i].tag == tag:
                del self._pila[i:]
                break

    def handle_data(self, data):
        self._pila[-1].contenido.append(data)

def _html(resp):
    parser = _ArbolHTML()
    parser.feed(resp.content.decode())
    parser.close()
    return parser.raiz

def _nombre_accesible(nodo):
    return (nodo.attrs.get("aria-label") or nodo.texto()).strip()

def _formularios_post(doc):
    return [
        f for f in doc.buscar("form") if (f.attrs.get("method") or "").lower() == "post"
    ]

def _submits(nodo):
    return [
        b for b in nodo.buscar("button") if b.attrs.get("type", "submit") == "submit"
    ] + nodo.buscar("input", type="submit")

def _navegacion_principal(doc):
    navs = doc.buscar("nav", **{"aria-label": "Navegación principal"})
    assert len(navs) == 1, "Se esperaba exactamente una navegación principal"
    return navs[0]

def _hrefs(nodo):
    return {a.attrs["href"] for a in nodo.buscar("a") if a.attrs.get("href")}
