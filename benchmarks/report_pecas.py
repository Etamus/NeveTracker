"""Build the December PEÇAS+ report from saved trials; never opens the operational database."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
from html import escape
from importlib.metadata import PackageNotFoundError, version
import json
from math import ceil
from pathlib import Path
import platform
import re
from statistics import mean, median
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

from catalog_reference import compare
import psutil


def report(root, out):
    corpus = root / "corpus"
    out.mkdir(exist_ok=True, parents=True)
    used = set()

    def load(stem):
        file = root / (stem + ".json")
        used.add(file)
        return json.loads(file.read_text(encoding="utf8"))

    def sample(name, cycle=0):
        return load(name)["cycles"][cycle]

    def n(x, digits=2):
        if x is None:
            return "—"
        if isinstance(x, str):
            return x
        return f"{x:.{digits}f}".replace(".", ",")

    def pct(data, percent):
        return (
            sorted(data)[max(0, ceil(len(data) * percent / 100) - 1)] if data else None
        )

    def mid(data):
        return median(data) if data else None

    def offer_ids(rows):
        return {(r["sku"], *o[:3]) for r in rows for o in r["offers"]}

    def profile(trial):
        rows = trial["rows"]
        latency = [r["seconds"] for r in rows]
        offers = [o for r in rows for o in r["offers"]]
        requests = [h for r in rows for h in r["http"]]
        failures = sum(h[2] != 200 for h in requests)
        signatures = Counter((r["sku"], h[0], h[1]) for r in rows for h in r["http"])
        stages = lambda key: [
            r["first"][key] for r in rows if key in r.get("first", {})
        ]
        vals = stages("valid_s")
        db = stages("committed_s")
        timed_http = [h[4] for h in requests if h[4]]
        return dict(
            n=len(rows),
            wall=trial["wall"],
            cpu=trial["cpu"],
            rss=trial["peak"] / 2**20,
            offers=len(offers),
            new_sources=len(offer_ids(rows)) if trial["cycle"] == 0 else None,
            sellers=len(
                set((o[0], o[1]) for o in offers if o[1] and o[1] != "Não informado")
            ),
            requests=len(requests),
            repeats=sum(v - 1 for v in signatures.values()),
            failures=failures,
            blocks=sum(h[2] in (401, 403, 429) for h in requests),
            connections=sum(h[1] > 0 for h in timed_http),
            mean=mean(latency),
            p50=mid(latency),
            p95=pct(latency, 95),
            p99=pct(latency, 99),
            first=mid(vals),
            committed=mid(db),
            recorded=len(db),
            first_in_batch=min(
                (
                    r["first"]["committed_s"] + r["stages"].get("queue_wait", 0)
                    for r in rows
                    if "committed_s" in r.get("first", {})
                ),
                default=None,
            ),
            sku_min=len(rows) * 60 / trial["wall"],
            offers_min=len(offers) * 60 / trial["wall"],
            new_sources_min=len(offer_ids(rows)) * 60 / trial["wall"]
            if trial["cycle"] == 0
            else None,
            req_offer=len(requests) / len(offers) if offers else None,
        )

    def table(headers, rows):
        def cells(row, tag):
            return "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in row)

        return (
            '<div class="scroll"><table><thead><tr>'
            + cells(headers, "th")
            + "</tr></thead><tbody>"
            + "".join("<tr>" + cells(r, "td") + "</tr>" for r in rows)
            + "</tbody></table></div>"
        )

    sections = []

    def add(title, body):
        sections.append("<section><h2>" + escape(title) + "</h2>" + body + "</section>")

    def para(s):
        return "<p>" + escape(s) + "</p>"

    modes = {"quick": "Rápida", "precise": "Precisa"}
    summary = {}
    network = []
    for mode, title in modes.items():
        for count in (16, 263):
            for tag, name in [
                ("finalA", "Entrada 1"),
                ("finalB", "Experimento 1"),
                ("finalB2", "Experimento 2"),
                ("finalA2", "Entrada 2"),
            ]:
                f = f"{tag}-{mode}-{count}"
                v = summary[f] = profile(sample(f))
                network.append(
                    [
                        title,
                        count,
                        name,
                        n(v["wall"]),
                        v["offers"],
                        v["requests"],
                        v["failures"],
                        v["connections"],
                        n(v["cpu"]),
                        n(v["rss"]),
                    ]
                )
        f = "delivery-live-" + mode
        v = summary[f] = profile(sample(f))
        network.append(
            [
                title,
                263,
                "Após revisão de identidade",
                n(v["wall"]),
                v["offers"],
                v["requests"],
                v["failures"],
                v["connections"],
                n(v["cpu"]),
                n(v["rss"]),
            ]
        )
        f = "identity-final-live-" + mode
        v = summary[f] = profile(sample(f))
        network.append(
            [
                title,
                v["n"],
                "Conferência final após otimizar identidade",
                n(v["wall"]),
                v["offers"],
                v["requests"],
                v["failures"],
                v["connections"],
                n(v["cpu"]),
                n(v["rss"]),
            ]
        )
    add(
        "Veredito de desempenho",
        para(
            "Nos dois pares alternados de 263 SKUs nos catálogos públicos, a mediana do lote preciso passou de 135,10 s para 112,52 s. A rápida passou de 64,49 s para 44,12 s, com grande variação entre tomadas. Na primeira conferência após a correção de identidade, a rápida trouxe 220 ofertas em 47,73 s e a precisa trouxe 219 em 50,09 s. Duas consultas à Brastemp excederam o prazo. A oferta faltante de W10531315 foi confirmada na repetição individual em 1,59 s, com frete de R$ 9,90 e prazo máximo de oito dias para o CEP 01001-000. A contagem do lote original preserva essa falha."
        )
        + para(
            "Na conferência ao vivo da última versão, "
            + " e ".join(
                f"a {label.lower()} levou {n(summary['identity-final-live-' + mode]['wall'])} s para {summary['identity-final-live-' + mode]['offers']} ofertas, com {summary['identity-final-live-' + mode]['failures']} falhas HTTP registradas"
                for mode, label in modes.items()
            )
            + "."
        )
        + para(
            "A descoberta em nove lojas continuou sendo o maior custo do painel misto. Para os mesmos quatro SKUs e oito ofertas atuais, as duas execuções de entrada levaram 48,04 e 36,41 s. A candidata inicial levou 71,92 e 61,27 s, a tomada com o parser otimizado levou 50,64 s e a versão final levou "
            + n(load("mixed-release-precise")["wall"])
            + " s. As buscas pelo modelo alternativo do refil acrescentaram sete leituras de página neste painel. O mecanismo de paginação com navegador chegou a confirmar mais ofertas. O custo depende das páginas acessíveis e das respostas de cada origem."
        ),
    )
    add(
        "O que foi medido",
        para(
            "O banco continha 263 SKUs distintos em PEÇAS+. Todos foram executados individualmente nos dois modos e em lotes. A amostra de 275 inclui mais 12 controles. Os catálogos públicos de Consul e Brastemp permitem comparar integralmente as mesmas referências, preços e vendedores. Um segundo painel usa páginas de produto, outros lojistas e fretes. O painel misto executa descoberta real. Cada processo criou seu SQLite temporário, sem copiar históricos de preços para simular descobertas."
        )
        + para(
            "Uma extração com todas as lojas e todos os CEPs tem custo diferente. Há indisponibilidade observada em fontes importantes. Um tempo do catálogo oficial não estima a duração dessa extração, nem garante uma melhora individual para todos os materiais."
        ),
    )
    add(
        "Tempo ao vivo por versão",
        para(
            "Busca em dois domínios de catálogo e persistência real, três SKUs em paralelo. A precisa também tenta checkout no CEP. As quatro tomadas alternaram entrada, candidata, candidata e entrada. As candidatas desse bloco antecedem a correção de cinco associações indevidas. A última linha de cada modo já aplica essa correção. TCP conta conexões de catálogo observadas pelo curl. Erros contam timeouts e respostas sem sucesso. Preços e disponibilidade podem variar entre tomadas."
        )
        + table(
            [
                "Modo",
                "SKUs",
                "Versão",
                "Lote (s)",
                "Ofertas retornadas",
                "HTTP",
                "Erros",
                "Novas TCP",
                "CPU (s)",
                "Pico MiB",
            ],
            network,
        ),
    )
    history = []
    for v in (
        "prior-pre",
        "prior-pre2",
        "prior-base",
        "prior-base2",
        "prior-result",
        "prior-result2",
    ):
        cold = profile(sample(v + "-fast"))
        warm = profile(sample(v + "-fast", 1))
        history.append(
            [
                v,
                n(cold["wall"]),
                n(warm["wall"]),
                cold["offers"],
                warm["offers"],
                cold["requests"],
                n(cold["committed"]),
            ]
        )
    add(
        "Regressão da rápida e auditoria anterior",
        para(
            "Repetimos os 16 códigos da auditoria anterior no painel público. pre = versão histórica, base = entrada desta etapa, result = candidata. Há ofertas de kits de duas ou três peças entre os 18 resultados da versão histórica para W10301562 e W10320833. A conferência de identidade exclui esses quatro anúncios da referência de unidades avulsas. A regressão anterior de 3,03 s para 6,65 s não se repete consistentemente. Também houve tomadas lentas de 16 SKUs com timeouts na tabela anterior. Os dados disponíveis não permitem atribuir toda a diferença original a uma única alteração de código."
        )
        + table(
            [
                "Versão",
                "Frio s",
                "Quente s",
                "Ofertas frio",
                "Ofertas quente",
                "HTTP frio",
                "1º commit p50 s",
            ],
            history,
        ),
    )
    details = []
    for m, title in modes.items():
        for count in (1, 16, 50, 100, 263, 275):
            stem = "delivery-batch-" + m if count == 263 else f"validated-{m}-{count}"
            for i, phase in enumerate(("Frio", "Quente")):
                k = stem + "-" + phase
                v = summary[k] = profile(sample(stem, i))
                details.append(
                    [
                        title,
                        count,
                        phase,
                        n(v["wall"]),
                        n(v["mean"]),
                        n(v["p50"]),
                        n(v["p95"]),
                        n(v["p99"]),
                        n(v["first_in_batch"]),
                        n(v["committed"]),
                        v["recorded"],
                        v["offers"],
                        n(v["sku_min"]),
                        n(v["offers_min"]),
                        n(v["req_offer"]),
                        v["repeats"],
                    ]
                )
    add(
        "Replay com os mesmos bytes e SQLite real",
        para(
            "Cada SKU, inclusive os que retornam zero, entra na distribuição de latências. p95 e p99 usam postos da amostra. O primeiro commit do lote inclui espera por trabalhador. A mediana de commit por SKU usa somente os que gravaram. “Quente” reutiliza o banco e as conexões do processo. Os dados comerciais vêm das mesmas respostas capturadas. O replay bloqueia a rede. Checkouts sem captura ficam indisponíveis. HTTP repetido significa mesma chave, SKU, loja e operação no mesmo ciclo."
        )
        + table(
            [
                "Modo",
                "n",
                "Ciclo",
                "Lote s",
                "Média s/SKU",
                "p50",
                "p95",
                "p99",
                "1º commit do lote s",
                "Commit p50 s",
                "SKUs com commit",
                "Ofertas",
                "SKUs/min",
                "Ofertas/min",
                "HTTP/oferta",
                "HTTP repetido",
            ],
            details,
        ),
    )
    quality = []
    for m, title in modes.items():
        for tag in ("ca", "cb", "cb2", "ca2"):
            trial = sample(f"{tag}-{m}")
            q = compare(corpus, trial)["metrics"]
            quality.append(
                [
                    title,
                    tag,
                    n(trial["wall"]),
                    q["detected"],
                    q["missing"],
                    q["outside_label"],
                    q["price_stock_correct"],
                ]
            )
        q = load("delivery-quality-batch-" + m)[0]["metrics"]
        quality.append(
            [
                title,
                "Final",
                n(sample("delivery-batch-" + m)["wall"]),
                q["detected"],
                q["missing"],
                q["outside_label"],
                q["price_stock_correct"],
            ]
        )
    price_change = load("consul-recheck-W11199342")
    add(
        "Identidade, cobertura e valor comparável",
        para(
            "Uma segunda implementação lê RefId exato, item e seller do catálogo integral recebido, independentemente do resolvedor. O universo rotulado contém 220 ofertas identificáveis entre os 263 SKUs nessas duas buscas. O checkout confirma a venda mínima do 326006453 em cinco unidades, R$ 209,50 por compra. O catálogo informa R$ 41,90 por unidade. A unidade de comparação é a compra mínima. Há ainda duas referências fornecidas diretamente pelo usuário nos marketplaces. Não existe um censo independente de vendedores para afirmar recall global."
        )
        + para(
            "Na última conferência ao vivo, os dois modos encontraram as 220 referências do catálogo. Em 219 casos, preço e estoque coincidiram com a captura inicial. O refil W11199342 da Consul passou de R$ "
            + n(price_change["captured"][0]["price"])
            + " para R$ "
            + n(price_change["current"][0]["price"])
            + ". Um novo GET independente ao catálogo, pelo RefId, mesmo item e vendedor, confirmou a alteração publicada. Ela foi mantida na observação ao vivo."
        )
        + table(
            [
                "Modo",
                "Tomada (ca=entrada, cb=candidata)",
                "Lote s",
                "Detectadas de 220",
                "Faltantes",
                "Fora da referência",
                "Preço e estoque corretos",
            ],
            quality,
        ),
    )
    cohort = [
        r["sku"]
        for r in json.loads((corpus / "materials.json").read_text(encoding="utf8"))
        if r.get("cluster") == "PEÇAS+"
    ]
    columns = [
        "SKU",
        "Modo",
        "Ciclo",
        "Antes individual (s)",
        "Depois individual (s)",
        "Variação (s)",
        "Ofertas antes",
        "Ofertas depois",
        "Ofertas exatas esperadas",
        "Referências recuperadas",
        "Preço e estoque corretos",
        "Fora da referência",
        "HTTP depois",
        "Primeira válida (s)",
        "Primeiro commit (s)",
        "Tempo ao vivo no lote (s)",
        "Ofertas ao vivo no lote",
        "Especialista testada por URL",
        "Status especialista",
        "Ofertas especialista",
        "Tempo de rede especialista (s)",
        "Tempo na última conferência ao vivo (s)",
        "Ofertas na última conferência ao vivo",
    ]
    specialty = {r["sku"]: r for r in load("specialists-delivery")["rows"]}
    per_sku = []
    individual = []
    for m, title in modes.items():
        live = {r["sku"]: r for r in sample("delivery-live-" + m)["rows"]}
        last_live = {r["sku"]: r for r in sample("identity-final-live-" + m)["rows"]}
        for i, phase in enumerate(("Frio", "Quente")):
            a = {r["sku"]: r for r in sample("individual-base-" + m, i)["rows"]}
            b = {r["sku"]: r for r in sample(f"identity-cpu-{m}-2", i)["rows"]}
            second = {r["sku"]: r for r in sample(f"identity-cpu-{m}-3", i)["rows"]}
            load("delivery-single-" + m)
            deltas = []
            for sku in cohort:
                r = b[sku]
                old = a[sku]
                http = r.get("http", [])
                first = r.get("first", {})
                q = compare(corpus, {"rows": [r]})["metrics"]
                individually = median((r["seconds"], second[sku]["seconds"]))
                delta = individually - old["seconds"]
                deltas.append(delta)
                per_sku.append(
                    [
                        sku,
                        title,
                        phase,
                        n(old["seconds"], 4),
                        n(individually, 4),
                        n(delta, 4),
                        len(old["offers"]),
                        len(r["offers"]),
                        q["exact"],
                        q["detected"],
                        q["price_stock_correct"],
                        q["outside_label"],
                        len(http),
                        n(first.get("valid_s"), 4),
                        n(first.get("committed_s"), 4),
                        n(live[sku]["seconds"]),
                        len(live[sku]["offers"]),
                        specialty[sku]["store"] or "",
                        specialty[sku]["status"],
                        len(specialty[sku]["offers"]),
                        n(specialty[sku]["network_s"]),
                        n(last_live[sku]["seconds"]),
                        len(last_live[sku]["offers"]),
                    ]
                )
            individual.append(
                [
                    title,
                    phase,
                    len(deltas),
                    sum(x < 0 for x in deltas),
                    sum(x > 0 for x in deltas),
                    n(mid(deltas)),
                ]
            )
    csvfile = out / "engenharia-pecas-2026-12-02-skus.csv"
    with csvfile.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(columns)
        writer.writerows(per_sku)
    add(
        "Resultados individuais",
        para(
            "Um trabalhador de SKU, lojas em paralelo. Comparação individual com a versão de entrada sobre a mesma captura. O tempo final de cada SKU é a mediana das duas tomadas da candidata. Os primeiros marcos de validação e de commit são os da primeira dessas tomadas. As colunas ao vivo do CSV medem o tempo individual dentro do lote concorrente. Variações pequenas também incluem disputa local por CPU e disco."
        )
        + table(
            [
                "Modo",
                "Ciclo",
                "SKUs",
                "Mais rápidos",
                "Mais lentos",
                "Diferença mediana s",
            ],
            individual,
        ),
    )
    normalization = []
    for mode, label in modes.items():
        trials = [load(f"identity-cpu-{mode}-{take}")["cycles"] for take in range(1, 5)]
        for cycle, phase in enumerate(("Frio", "Quente")):
            versions = [trial[cycle] for trial in trials]

            def commercial_output(run):
                return {r["sku"]: sorted(r["offers"], key=str) for r in run["rows"]}

            reference = commercial_output(versions[0])
            mismatches = set()
            for run in versions[1:]:
                actual = commercial_output(run)
                mismatches.update(
                    k
                    for k in reference.keys() | actual.keys()
                    if reference.get(k) != actual.get(k)
                )
            normalization.append(
                [
                    label,
                    phase,
                    len(reference),
                    *[n(run["wall"]) for run in versions],
                    n(median(versions[i]["wall"] for i in (0, 3))),
                    n(median(versions[i]["wall"] for i in (1, 2))),
                    len(mismatches),
                ]
            )
    add(
        "Custo de confirmar a identidade no fluxo completo",
        para(
            "Este último ensaio partiu da versão que já corrigia kits, estoque e compatibilidade. O perfil apontava repetição da normalização de títulos, modelos e códigos a cada comparação. A alternativa memoriza até 4.096 textos com no máximo 512 caracteres, sem guardar nenhuma observação comercial. Repetimos 263 extrações individuais com SQLite em cada tomada e comparamos todos os campos retornados por SKU. A rápida ficou mais veloz nos dois ciclos. O ganho em tempo total da precisa ficou dentro da variação das tomadas."
        )
        + table(
            [
                "Modo",
                "Ciclo",
                "SKUs",
                "Entrada 1 s",
                "Candidata 1 s",
                "Candidata 2 s",
                "Entrada 2 s",
                "Entrada mediana s",
                "Candidata mediana s",
                "SKUs com divergência",
            ],
            normalization,
        ),
    )
    mixed = []
    for m, title in modes.items():
        for v in ("A", "B", "B2", "A2", "D", "release"):
            f = f"mixed-{v}-{m}"
            if not (root / (f + ".json")).exists():
                continue
            test = load(f)
            for r in test["rows"]:
                mixed.append(
                    [
                        title,
                        v,
                        r["sku"],
                        n(r["seconds"]),
                        r["rounds"],
                        len(r["offers"]),
                        n(r.get("first", {}).get("committed_s")),
                        r.get("error")
                        or ("pendente" if r.get("more_work") else "encerrado"),
                    ]
                )
    add(
        "Descoberta real em vários domínios",
        para(
            "Nove fontes acessíveis na rodada, dois SKUs em paralelo, CEP 01001-000, páginas conhecidas e descoberta por termos. A e B são a versão de entrada e a nova. Este painel isola o HTTP público e desativa reabertura por navegador, recuperação de 403 por outro transporte e busca externa. Bloqueios, catálogos que não liberaram cards e fallbacks sem resultado constam nas limitações por loja. Shopee e Mercado Livre tiveram verificação separada. As execuções que encerram podem conter falhas de loja."
        )
        + table(
            [
                "Modo",
                "Versão",
                "SKU",
                "Tempo s",
                "Rodadas",
                "Ofertas atuais",
                "1º commit s",
                "Estado",
            ],
            mixed,
        ),
    )
    unrestricted = load("mixed-precise")
    add(
        "Custo da descoberta com fallback de navegador",
        para(
            "Uma execução adicional na versão candidata percorreu as mesmas nove lojas permitindo o fallback de paginação do projeto. Tempo do lote de quatro SKUs: "
            + n(unrestricted["wall"])
            + " s. Houve "
            + str(sum(len(r["offers"]) for r in unrestricted["rows"]))
            + " ofertas. O fallback melhora a cobertura em algumas lojas e alonga a execução. Os horários de rede são diferentes. A precisão com todos os métodos habilitados não pode adotar o tempo do catálogo como estimativa."
        )
        + table(
            ["SKU", "Segundos", "Rodadas", "Ofertas", "Primeira gravação s"],
            [
                [
                    r["sku"],
                    n(r["seconds"]),
                    r["rounds"],
                    len(r["offers"]),
                    n(r.get("first", {}).get("committed_s")),
                ]
                for r in unrestricted["rows"]
            ],
        ),
    )
    store = []
    pages = load("delivery-products") + load("additional-products")
    for key in sorted({r["store"] for r in pages}):
        rr = [r for r in pages if r["store"] == key]
        oo = [x for r in rr for x in r["offers"]]
        store.append(
            [
                key,
                len(rr),
                sum(r.get("http") is not None for r in rr),
                sum(r.get("http") == 200 for r in rr),
                len({(o["fields"].get("url"), o["fields"].get("store")) for o in oo}),
                sum(
                    o.get("cep")
                    and o["fields"].get("shipping_cost") is not None
                    and o["fields"].get("delivery_max_days") is not None
                    or 0
                    for o in oo
                ),
                ", ".join(
                    f"{k} ×{v}"
                    for k, v in Counter(str(r.get("status")) for r in rr).items()
                ),
            ]
        )
    add(
        "Páginas individuais e logística",
        para(
            "A captura de HTTP identifica a resposta da origem. O replay repete leitura dos mesmos bytes, identidade, normalização, enriquecimento por CEP e gravação. Casos adiados após uma recusa contam no painel, sem fabricar uma nova requisição. No ensaio pareado com 55 casos, compare as durações abaixo. A matriz de todos os CEPs do país não foi executada."
        )
        + table(
            ["Versão", "Rodada 1 s", "Rodada 2 s"],
            [
                [
                    k,
                    *[
                        n(sum(r.get("total_s", 0) for r in load(f"pdp-{v}{i}")))
                        for i in (2, 3)
                    ],
                ]
                for k, v in [("Entrada", "base"), ("Nova", "current")]
            ],
        )
        + table(
            [
                "Fonte",
                "Casos",
                "HTTP real",
                "HTTP 200",
                "Ofertas distintas",
                "Cotações com frete e prazo",
                "Status do painel",
            ],
            store,
        ),
    )
    a = load("shopee-authorized-product")
    s = load("authorized-search-stage2")[0]
    z = load("shopee-cep-reference")["quotes"]
    ml = load("user-reference-market")["mercado_livre"]
    repeat_ml = load("ml-signoff-listing")
    page2 = load("shopee-page2")
    add(
        "Mercado Livre e Shopee · W11199342",
        para(
            f"Shopee. A página de busca liberou {s['found']} cartões. O resolvedor identificou {len(s['matches'])} oferta do refil CIX06AX. O anúncio {s['matches'][0]['item_id']} da loja {s['matches'][0]['shop_id']} confirmou {a['offer']['store']}, R$ {n(a['offer']['price'])} e estoque. A transação da oferta foi confirmada no banco de teste. A consulta da segunda página terminou com {page2.get('search', {}).get('status', page2.get('status'))}. A enumeração completa de vendedores permanece em aberto."
        )
        + table(
            ["CEP", "Frete", "Prazo", "Unidade"],
            [
                [k, n(v["shipping_cost"]), v["delivery_max_days"], "dias corridos"]
                for k, v in z.items()
            ],
        )
        + para(
            f"Mercado Livre. O usuário localizou o anúncio {ml['id']}. O navegador utilizado pelo coletor recebeu HTTP {ml['http']} ao abrir esse anúncio. Na conferência final o mesmo endereço respondeu HTTP {repeat_ml.get('http')}, com {repeat_ml['saved']} ofertas gravadas. As buscas públicas conhecidas redirecionaram para verificação. A coleta comercial automática permanece bloqueada. O anúncio informado constitui referência independente de existência."
        ),
    )
    add(
        "Alcance dos canais oficiais de marketplace",
        para(
            "No Mercado Livre, o anúncio indicado contém o produto de vendedor MLBU2458171152 e a condição de venda MLB5431227691. Uma página agregada pode corresponder a várias condições comerciais. Para comparar vendedores, é preciso manter o anúncio e a variante de cada oferta. A documentação oficial distingue catálogo, User Products e itens, e mostra chamadas autenticadas. O acesso autorizado deste teste não confirmou a oferta pelo anúncio nem disponibilizou uma credencial de aplicativo com as permissões necessárias."
        )
        + para(
            "Na Shopee, o anúncio informa loja 342086228, item 19100445617 e seleção do modelo 162441626907. A API de afiliados documenta listas de ofertas elegíveis, links e relatórios. A documentação consultada não estabelece cobertura de todos os vendedores do Brasil nem frete por CEP. A página comercial e a cotação por destino foram os dois canais efetivamente validados nesta rodada. Nenhuma credencial de afiliado foi presumida."
        ),
    )
    prof = sample("delivery-live-precise")
    parts = Counter()
    phase = []
    for r in prof["rows"]:
        parts.update(r.get("stages", {}))
        phase.extend(h[4] for h in r["http"] if h[4])
    measured = [
        "queue_wait",
        "slot_wait",
        "plan_identity",
        "plan_batch",
        "discover",
        "collect",
        "identity",
        "validation",
        "logistics",
        "persist",
        "sql_BEGIN",
        "serialize",
    ]
    discovery = load("mixed-D-precise")
    phase_names = {
        "discover": "Descoberta por loja",
        "page_fetch": "Leitura das páginas de resultados",
        "seller_enqueue": "Agendamento de páginas de vendedores",
        "seller_pages": "Leitura dos vendedores",
        "pagination": "Paginação",
        "slot_wait": "Espera por capacidade",
        "enrich_detail": "Enriquecimento de detalhes",
        "logistics": "Cotação",
        "html_parse": "Parsing do produto",
        "identity": "Identidade",
        "validation": "Validação",
        "persist": "Persistência da oferta",
        "serialize": "Serialização",
    }
    add(
        "Caminho crítico e recursos",
        para(
            "Somas de segundos de trabalhador podem se sobrepor e exceder o tempo de parede. A espera de fila mede tempo entre submissão e início. O perfil do painel misto tem a busca e a paginação de lojas no caminho crítico. No painel de catálogos, TLS e espera pela resposta mudam muito entre tomadas. Persistência e validação são relevantes no replay local. A instrumentação SQL mede o tempo de BEGIN IMMEDIATE para reserva do escritor. DNS/TCP/TLS são cumulativos no curl e medidos nos GETs. A RAM de pico representa o processo da aplicação, excluindo processos de navegador externos. Não foi possível atribuir exatamente tempo ocioso por trabalhador ou memória por SKU."
        )
        + table(
            ["Etapa", "Segundos acumulados na nova execução precisa de 263"],
            [[k, n(parts[k])] for k in measured],
        )
        + table(
            ["Nove lojas · quatro SKUs", "Chamadas observadas", "Segundos acumulados"],
            [
                [
                    name,
                    sum(r["counts"].get(key, 0) for r in discovery["rows"]),
                    n(sum(r["stages"].get(key, 0.0) for r in discovery["rows"])),
                ]
                for key, name in phase_names.items()
            ],
        )
        + para(
            "Uma chamada de descoberta pode passar pela paginação e pela espera por capacidade. Somar as linhas contabilizaria trechos simultâneos e chamadas internas mais de uma vez. Zero indica que o ponto instrumentado não foi chamado nesse ensaio."
        )
        + table(
            [
                "GETs instrumentados",
                "DNS p50 ms",
                "Conexão p50 ms",
                "TLS p50 ms",
                "1º byte p50 ms",
                "Transferência completa p95 ms",
            ],
            [
                [len(phase)]
                + [
                    n(1000 * pct([x[i] for x in phase], 95 if i == 4 else 50))
                    for i in range(5)
                ]
            ],
        ),
    )
    schedules = []
    for pre, post in zip(load("planning-base"), load("planning-release")):
        schedules.append(
            [
                pre["size"],
                len(pre["plan"]),
                n(1000 * median(pre["plan"])),
                n(1000 * median(post["plan"])),
                n(1000 * pct(post["plan"], 95)),
            ]
        )
    add(
        "Fila, escala e recuperação",
        para(
            "As fatias de até 12 rodadas ou 180 s permitem devolver o trabalhador à fila. Os limites de 40 fontes por rodada, 12 por loja e três lojas de descoberta continuam protegendo memória e oportunidades das outras lojas. O slot de rede muda de domínio antes de uma requisição aninhada. O acesso à mesma conta permanece serializado. O planejamento agora seleciona IDs no banco e verifica existência de trabalho por SQL. O caso de 2.000 mede a fila com IDs de carga, sem consulta artificial às lojas. Os testes de cancelamento cobrem liberação de recursos e filas. O tempo da recuperação humana de um CAPTCHA é indeterminado."
        )
        + table(
            [
                "Itens",
                "Amostras/versão",
                "Planejar antes p50 ms",
                "Depois p50 ms",
                "Depois p95 ms",
            ],
            schedules,
        ),
    )
    restart = []
    for tag in ("base", "final"):
        timings = load("restart-" + tag)
        restart.append(
            [
                tag,
                len(timings),
                n(1000 * median(r["recovery_s"] for r in timings)),
                n(1000 * median(r["cancel_s"] for r in timings)),
                n(median(r["process_restart_s"] for r in timings)),
            ]
        )
    add(
        "Interrupção entre processos",
        para(
            "Três reinícios com um SQLite descartável por tomada. O primeiro processo encerra com um SKU concluído, um em execução e outro na fila. Um novo processo reabre o banco, recupera a tentativa pendente e cancela os restantes. Asserções verificam a ordem, o número da tentativa e a preservação do SKU concluído. O tempo do processo inclui importações e encerramento. Este teste exercita a fila real e não acessa lojas."
        )
        + table(
            [
                "Versão",
                "n",
                "Recuperação p50 ms",
                "Cancelar p50 ms",
                "Processo completo p50 s",
            ],
            restart,
        ),
    )
    specialty_rows = []
    for tag in ("A", "B", "C", "delivery"):
        run = load("specialists-" + tag)
        for store in sorted({r["store"] or "Sem URL validada" for r in run["rows"]}):
            rows = [
                r for r in run["rows"] if (r["store"] or "Sem URL validada") == store
            ]
            specialty_rows.append(
                [
                    tag,
                    store,
                    len(rows),
                    sum(bool(r["http"]) for r in rows),
                    sum(len(r["offers"]) for r in rows),
                    sum(any(o[4] == "out_of_stock" for o in r["offers"]) for r in rows),
                    n(sum(r.get("parse_write_s", 0) for r in rows)),
                    ", ".join(
                        f"{k} ×{v}"
                        for k, v in Counter(str(r["status"]) for r in rows).items()
                    ),
                ]
            )
    add(
        "Conferência direta de cada material em lojas especializadas",
        para(
            "Para cada um dos 263 materiais, procuramos no inventário uma URL previamente validada de Gold Service, Friolar, ComClick ou Dufrio. Distribuímos os materiais entre essas lojas, uma URL por material elegível. Fizemos GET público com concorrência máxima de um por loja. No primeiro 401, 403, 429 ou 503 adiamos as demais URLs daquele domínio. Ambas as versões leram os mesmos bytes, normalizaram e gravaram as ofertas em bancos de teste separados. O total de parsing e gravação exclui rede. O CSV inclui a situação de cada SKU."
        )
        + table(
            [
                "Versão",
                "Fonte",
                "SKUs",
                "Consultas realizadas",
                "Ofertas gravadas",
                "SKUs sem estoque",
                "Parsing e escrita s",
                "Estados",
            ],
            specialty_rows,
        ),
    )
    add(
        "Falsos negativos confirmados no painel independente",
        para(
            "Sete páginas exibiam no título o código exato da peça, mas o resolvedor interpretava o aparelho compatível como produto solicitado. Em ComClick, a página do W10638550 identificava um par de filtros, a mesma embalagem de duas unidades do cadastro. O W11344668 citava lavadora, enquanto a Brastemp especifica lava-louças. A versão entregue mantém essa associação divergente fora do comparativo. A forma de gelo foi confirmada como sem estoque diretamente no painel de compra. As execuções A, B, C e delivery documentam a entrada, a otimização inicial e as duas conferências de identidade."
        )
        + table(
            ["SKU", "Fonte", "Evidência comercial visível na captura"],
            [
                ["W10686100", "Friolar", "Placa de potência · R$ 205,21 no Pix"],
                ["W10780260", "Friolar", "Placa de potência · R$ 290,22 no Pix"],
                ["W10797831", "Friolar", "Placa de controle 220V · R$ 413,04 no Pix"],
                ["W11109236", "Gold Service", "Forma de gelo · indisponível"],
                ["W11132264", "Gold Service", "Grade trempe · R$ 48,65"],
                ["W11510292", "Friolar", "Interruptor duplo · R$ 48,35 no Pix"],
                ["W11629019", "Friolar", "Bandeja de evaporação · R$ 23,59 no Pix"],
                ["W10638550", "ComClick", "PDP identifica a venda do par de filtros"],
            ],
        ),
    )
    for mode in modes:
        load("final-live16-" + mode)
    load("shopee-signoff-pdp")
    dom_trials = []
    for code in ("D", "C2", "C3", "pinnedD"):
        result = load("specialists-" + code)
        dom_trials.append(
            [
                code,
                n(result["processing_s"]),
                sum(len(r["offers"]) for r in result["rows"]),
            ]
        )
    differences = []
    for before, after in (("C2", "D"), ("C3", "pinnedD")):
        old = load("specialists-" + before)["rows"]
        new = load("specialists-" + after)["rows"]
        differences.append(
            sum(
                r["sku"] != t["sku"]
                or r.get("commercial_fields") != t.get("commercial_fields")
                for r, t in zip(old, new, strict=True)
            )
        )
    add(
        "Custo do parsing em 196 PDPs com escrita no SQLite",
        para(
            "O perfil de CPU mostrou repetição de seletores sobre toda a página na leitura de parcelamento e de quem entrega. A versão D localiza primeiro o painel comercial com a árvore HTML que o Scrapy já construiu. A regra de texto visível continua excluindo recomendações. C2 e C3 usam a implementação anterior. Os 21 campos comerciais foram comparados para cada SKU. Os dois pares tiveram, respectivamente, "
            + " e ".join(map(str, differences))
            + " SKUs com campos divergentes. A entrega também corrige estoque e compatibilidade. As versões intermediárias isolam o custo do parsing."
        )
        + table(["Tomada", "Parsing, validação e escrita (s)", "Ofertas"], dom_trials),
    )
    observed = [
        o for row in specialty.values() for o in row.get("commercial_fields", [])
    ]
    fields = [
        ("Vendedor", "store"),
        ("Disponibilidade", "availability"),
        ("Preço", "price"),
        ("Preço a prazo", "installment_price"),
        ("Número de parcelas", "installment_count"),
        ("Frete", "shipping_cost"),
        ("Prazo mínimo", "delivery_min_days"),
        ("Prazo máximo", "delivery_max_days"),
        ("Responsável pela entrega", "fulfilled_by"),
    ]
    completeness = []
    for label, group in (
        ("Em estoque", [o for o in observed if o["availability"] == "in_stock"]),
        ("Sem estoque", [o for o in observed if o["availability"] == "out_of_stock"]),
    ):
        completeness.append(
            [label, len(group)]
            + [
                sum(
                    o.get(key) not in (None, "", "Não informado", "unknown")
                    for o in group
                )
                for _, key in fields
            ]
        )
    add(
        "Completude das páginas de produto",
        para(
            "Campos presentes após a coleta das páginas de quatro lojas especializadas. O número de cotações por CEP obtidas no checkout aparece no painel de logística. Um campo vazio permanece desconhecido. O frete de valor zero confirmado entra na contagem."
        )
        + table(
            ["Disponibilidade", "Ofertas"] + [title for title, _ in fields],
            completeness,
        ),
    )
    tech = []
    for group, values in [
        ("JSON", ["standard", "orjson", "msgspec"]),
        ("HTTP", ["curl", "httpx", "requests"]),
    ]:
        pfx = "tech" if group == "JSON" else "http"
        for v in values:
            trials = [sample(f"{k}-{v}", i) for k in (pfx, pfx + "2") for i in (0, 1)]
            tech.append(
                [
                    group,
                    v,
                    len(trials),
                    ", ".join(n(r["wall"]) for r in trials),
                    ", ".join(
                        str(sum(len(row["offers"]) for row in r["rows"]))
                        for r in trials
                    ),
                ]
            )
    reactors = []
    for w in (0, 2, 4):
        for pre in ("reactor", "reactor2"):
            r = load(pre + "-" + str(w))
            reactors.append(
                [
                    w,
                    r["pages"],
                    n(r["wall"]),
                    n(r["max_reactor_gap"]),
                    n(r["peak"] / 2**20),
                    r["failed"],
                    r["sha256"][:12],
                ]
            )
    add(
        "Experimentos tecnológicos",
        para(
            "Clientes HTTP medidos em 16 SKUs ao vivo, alternando a ordem. Decodificadores medidos em replay de 100 materiais com escrita e serialização. A rede, o SQLite e a carga concorrente superaram parte das diferenças locais. A troca geral do cliente ou do decodificador exigiria mais evidência no ambiente operacional. Requests, curl e Scrapy continuam compatíveis com o Windows. O pool dedicado de dois parsers mantém o reactor disponível para tráfego e cancelamento em HTML volumoso. As assinaturas de campos comerciais coincidiram em todas as tomadas. A medição do reactor simula a chegada simultânea das respostas capturadas e exclui o tempo de rede."
        )
        + table(
            [
                "Teste",
                "Alternativa",
                "Tomadas",
                "Tempo s por tomada",
                "Ofertas por tomada",
            ],
            tech,
        )
        + table(
            [
                "Workers de parsing",
                "Respostas",
                "Total s",
                "Maior pausa do reactor s",
                "Pico MiB",
                "Falhas",
                "Assinatura comercial",
            ],
            reactors,
        )
        + para(
            "As alternativas avaliadas incluem aiohttp e HTTPX para I/O assíncrono, selectolax e Parsel para HTML, extruct para dados estruturados e msgspec/orjson para JSON. Preservamos extração de estados JavaScript e validação por oferta onde a página depende dessas fontes. lxml foi aplicado nas duas lojas com equivalência de campos demonstrada. A migração geral para asyncio ou uso de GPU não tem benefício demonstrado nesse fluxo."
        ),
    )
    add(
        "Alterações de arquitetura",
        para(
            "O modo rápido tem orçamento próprio, listagens de primeira página, prazo propagado e exceção limitada para PDP da Dufrio. Corrigimos a perda de observações simultâneas na promoção da transação de leitura do SQLite para escrita. A transação agora é curta, separada da rede e compartilhada pelos dois modos. Lotes isolam erros individuais. Uma oferta única dispensa savepoint. Um timeout mantém o histórico identificado como histórico."
        )
        + para(
            "Na precisa, lojas com cadastro estável podem gravar as ofertas conhecidas imediatamente após a coleta desse grupo, antes de concluir a descoberta independente. Lojas descobertas avançam conforme o orçamento disponível. Um sucesso em URL conhecida permite nova descoberta periódica de vendedores. O pool persistente de catálogos conserva conexões por trabalhador. Os limites por domínio e Retry-After continuam em vigor. Os sitemaps compartilham apenas URLs de catálogo. Um consumidor com prazo curto pode desistir de aguardar outro leitor."
        )
        + para(
            "A identidade distingue componente, kit, variação e pacote mínimo. O código do refil depende de referência do fabricante e de evidência no próprio anúncio. A Shopee mantém cursores separados por página, descarta recomendações externas à busca e conserva o modelo escolhido no link. Uma URL alternativa só reaproveita uma observação feita nesta chamada para o mesmo anúncio, lojista e destino. Falhas e URLs com variações seguem avaliação individual."
        )
        + para(
            "Permanecem barreiras entre coleta de fontes conhecidas e início da descoberta, e entre páginas consecutivas de um cursor. Uma fila persistente separada por oferta/CEP não foi introduzida nesta etapa. Não há base para prometer o tempo de 275 SKUs em todas as lojas ou para afirmar que se esgotaram as possibilidades."
        ),
    )
    refs = {
        "Brastemp · aplicação da válvula W11344668": "https://www.brastemp.com.br/valvula-de-entrada-alta-vazao-para-lava-loucas-brastemp-127v-w11344668/p",
        "Modelo W11199342 no catálogo Consul": "https://www.consul.com.br/pecas-de-reposicao/para-beber/pecas-de-purificador/refil",
        "VTEX · produto e multiplicador de unidades": "https://developers.vtex.com/docs/apps/vtex.product-price",
        "VTEX · checkout e valores da venda": "https://developers.vtex.com/docs/guides/orderform-fields",
        "SQLite · isolamento de snapshots e escrita": "https://www.sqlite.org/isolation.html",
        "Scrapy AutoThrottle": "https://docs.scrapy.org/en/latest/topics/autothrottle.html",
        "Twisted · execução fora do reactor": "https://docs.twisted.org/en/stable/core/howto/threading.html",
        "HTTPX · reaproveitamento de conexões": "https://www.python-httpx.org/advanced/clients/",
        "aiohttp · tracing": "https://docs.aiohttp.org/en/stable/tracing_reference.html",
        "curl_cffi": "https://github.com/lexiforest/curl_cffi",
        "selectolax": "https://github.com/rushter/selectolax",
        "extruct": "https://github.com/scrapinghub/extruct",
        "orjson": "https://github.com/ijl/orjson",
        "msgspec": "https://github.com/jcrist/msgspec",
        "Mercado Livre · busca oficial": "https://developers.mercadolibre.com.ar/en_us/application-manager/products-search",
        "Mercado Livre · catálogo de produtos": "https://developers.mercadolivre.com.br/pt_br/buscador-de-produtos",
        "Mercado Livre · condições de venda e variações": "https://developers.mercadolivre.com.br/pt_br/variacoes/preco-variacao",
        "Shopee Brasil · portal oficial de afiliados": "https://affiliate.shopee.com.br/open_api",
        "Shopee · acesso autorizado a APIs": "https://help.shopee.sg/portal/10/article/191702-API-Access",
        "Anúncio usado na conferência da Shopee": "https://shopee.com.br/Refil-Filtro-Consul-CIX06AX-para-Purificador-Consul-CPB34-CPC31-i.342086228.19100445617?extraParams=%7B%22display_model_id%22%3A162441626907%2C%22model_selection_logic%22%3A3%7D",
        "Anúncio usado na conferência do Mercado Livre": "https://www.mercadolivre.com.br/refil-filtro-original-consul-cix06ax-cpc31-cpb34-w11199342/up/MLBU2458171152?pdp_filters=item_id:MLB5431227691",
    }
    source_ref = subprocess.check_output(
        ["git", "rev-parse", "refs/benchmarks/pecas-20261202/resultado"], text=True
    ).strip()
    base_ref = "7ae72fbc9badfc5ebac193061b9e2049c0c6c030"
    files = subprocess.check_output(
        ["git", "diff", "--name-only", base_ref, source_ref], text=True
    ).splitlines()
    deps = {}
    for package in (
        "SQLAlchemy",
        "curl_cffi",
        "Scrapy",
        "Twisted",
        "beautifulsoup4",
        "lxml",
        "requests",
        "httpx",
        "playwright",
        "chompjs",
        "cachetools",
        "psutil",
    ):
        try:
            deps[package] = version(package)
        except PackageNotFoundError:
            pass
    env = {
        "baseline": base_ref,
        "historical": "fd57841",
        "release": source_ref,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "dependencies": deps,
        "cpus": psutil.cpu_count(),
        "physical_memory_MiB": int(psutil.virtual_memory().total / 2**20),
    }
    log = root / "signoff-tests.log"
    data = log.read_bytes()
    output = data.decode(
        "utf-16" if data.startswith(b"\xff\xfe") else "utf-8", errors="replace"
    )
    result = re.search(r"Ran\s+(\d+) tests in ([\d.]+)s\s+OK\b", output)
    if not result:
        raise ValueError("Não há resultado completo da suíte de regressão do backend.")
    suite = env["backend_tests"] = dict(
        tests=int(result[1]), seconds=float(result[2]), result="OK", run=log.name
    )
    add(
        "Reprodução e reversão",
        para(
            "Data da coleta e dos testes: 2 de dezembro de 2026, horário de Brasília. A árvore de entrada inclui o trabalho local da auditoria anterior. A versão anterior à primeira auditoria é fd57841. A e B podem ser consultadas pelas referências Git de benchmark, sem alterar a branch de trabalho. Em outro diretório, git worktree add --detach seguido do caminho e da referência permite reproduzir qualquer versão com um ambiente Python separado."
        )
        + para("Entrada " + base_ref + " · código entregue " + source_ref)
        + para(
            f"Regressão do backend em SQLite de teste: {suite['tests']} testes aprovados em {n(suite['seconds'])} s."
        )
        + para(
            f"{env['platform']}, Python {env['python']}, {env['cpus']} processadores lógicos e {env['physical_memory_MiB']} MiB de RAM. "
            + " · ".join(k + " " + v for k, v in deps.items())
        )
        + "<pre>"
        + escape(
            "python benchmarks/capture_pecas.py --db backend/precos.db --out corpus\npython benchmarks/capture_logistics.py --help\npython benchmarks/flow_pecas.py --backend backend --corpus corpus --mode precise --count 263 --parts-only --cycles 2 --out preciso.json\npython benchmarks/catalog_reference.py --corpus corpus --input preciso.json --out qualidade.json\npython benchmarks/queue_load.py --backend backend --out fila.json\npython benchmarks/mixed_storefronts.py --backend backend --corpus corpus --known --mode precise --out misto.json\npython benchmarks/marketplace_witness.py --help"
        )
        + "</pre>"
        + para(
            "As capturas originais estão na pasta local .artifacts/engenharia2/corpus. Recapturar páginas em outra data pode alterar o preço e a disponibilidade. O ZIP entrega as medições comerciais, o ambiente e as assinaturas das capturas. Perfis, cookies e páginas pessoais ficam fora do pacote."
        )
        + "<details><summary>Arquivos modificados nesta etapa</summary><pre>"
        + escape("\n".join(files))
        + "</pre></details>",
    )
    add(
        "Referências",
        "<ul>"
        + "".join(
            '<li><a href="'
            + escape(url, quote=True)
            + '">'
            + escape(label)
            + "</a></li>"
            for label, url in refs.items()
        )
        + "</ul>",
    )
    doc = (
        '<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Engenharia de extração · PEÇAS+</title><style>body{font:16px/1.55 "Segoe UI",sans-serif;color:#192128;max-width:1160px;margin:36px auto;padding:0 22px}h1{font-size:2.2rem}h2{font-size:1.4rem;margin:2.15em 0 .4em}p{max-width:95ch}.scroll{overflow:auto;margin:1em 0}table{border-collapse:collapse;font-size:.9rem}td,th{padding:.45rem .65rem;border:1px solid #d6dce0;text-align:left}th{background:#edf2f4}tr:nth-child(even){background:#f7f9fa}a{color:#085d73}pre{overflow:auto;background:#f1f4f5;padding:12px}summary{cursor:pointer}</style><main><h1>Engenharia de extração · PEÇAS+</h1><p>NeveTracker · 2 de dezembro de 2026</p>'
        + "".join(sections)
        + "</main></html>"
    )
    (out / "engenharia-pecas-2026-12-02.html").write_text(doc, encoding="utf8")
    for v in (
        "prior-pre",
        "prior-pre2",
        "prior-base",
        "prior-base2",
        "prior-result",
        "prior-result2",
    ):
        load(v + "-fast")
    for v in (
        "queue-postal-base",
        "queue-postal-release",
        "mixed-precise",
        "mixed-quick",
        "delivery-timeout-recheck",
        "witness-live-precise",
        "witness-live-quick",
    ):
        load(v)
    with ZipFile(
        out / "engenharia-pecas-2026-12-02-medicoes.zip", "w", ZIP_DEFLATED
    ) as z:
        for f in sorted(used):
            z.write(f, "ensaios/" + f.name)
        z.writestr("resumo.json", json.dumps(summary, ensure_ascii=False, indent=2))
        z.writestr("ambiente.json", json.dumps(env, ensure_ascii=False, indent=2))
        z.writestr(
            "capturas-sha256.json",
            json.dumps(
                {
                    f.relative_to(corpus).as_posix(): sha256(f.read_bytes()).hexdigest()
                    for f in sorted(corpus.rglob("*"))
                    if f.is_file()
                },
                indent=2,
            ),
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trials", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    report(args.trials, args.out)
