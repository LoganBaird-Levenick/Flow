"""Sites where a mistake is expensive: banks, payments, health, taxes and proof of identity.

Flow asks before an agent opens one of these with the user's logins. The list is fixed, so that no
page and no model can talk its way around it. It is incomplete, as such a list always is: users can
add sites of their own.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .settings import belongs

BANK, MONEY, HEALTH, STATE = "bank", "money", "health", "state"

LISTS = {
    BANK: """
        chase.com bankofamerica.com wellsfargo.com citi.com capitalone.com usbank.com pnc.com
        truist.com td.com tdbank.com americanexpress.com discover.com ally.com marcus.com
        synchrony.com navyfederal.org usaa.com chime.com sofi.com citizensbank.com key.com
        regions.com 53.com huntington.com mtb.com bmo.com hsbc.com santander.com santanderbank.com
        rbc.com rbcroyalbank.com scotiabank.com cibc.com nbc.ca desjardins.com tangerine.ca
        simplii.com
        barclays.co.uk barclays.com hsbc.co.uk lloydsbank.com lloydsbank.co.uk halifax.co.uk
        bankofscotland.co.uk natwest.com rbs.co.uk santander.co.uk nationwide.co.uk tsb.co.uk
        firstdirect.com co-operativebank.co.uk metrobankonline.co.uk virginmoney.com monzo.com
        starlingbank.com aib.ie bankofireland.com permanenttsb.ie
        sparkasse.de haspa.de deutsche-bank.de db.com postbank.de commerzbank.de comdirect.de ing.de
        dkb.de hypovereinsbank.de targobank.de santander.de consorsbank.de norisbank.de vr.de gls.de
        ethikbank.de apobank.de bw-bank.de lbbw.de 1822direkt.de c24.de n26.com
        sparkasse.at erstebank.at bankaustria.at raiffeisen.at bawag.at easybank.at volksbank.at
        oberbank.at
        ubs.com credit-suisse.com postfinance.ch raiffeisen.ch zkb.ch migrosbank.ch cler.ch
        neon-free.ch yuh.com bcv.ch bekb.ch
        bnpparibas bnpparibas.com bnpparibas.net credit-agricole.fr societegenerale.fr sg.fr
        caisse-epargne.fr banquepopulaire.fr creditmutuel.fr cic.fr labanquepostale.fr
        boursobank.com boursorama.com hellobank.fr fortuneo.fr lcl.fr monabanq.com
        bbva.es bbva.com bbva.mx bancosantander.es caixabank.es bankinter.com bancsabadell.com
        unicajabanco.es kutxabank.es ing.es openbank.es abanca.com ibercaja.es
        intesasanpaolo.com unicredit.it bancobpm.it bper.it mps.it poste.it fineco.it finecobank.com
        ing.it bancamediolanum.it bnl.it credem.it
        cgd.pt millenniumbcp.pt novobanco.pt santander.pt bancobpi.pt activobank.pt
        ing.nl rabobank.nl abnamro.nl snsbank.nl asnbank.nl triodos.nl knab.nl bunq.com
        kbc.be belfius.be bnpparibasfortis.be ing.be argenta.be crelan.be
        pkobp.pl ipko.pl mbank.pl ing.pl santander.pl pekao24.pl pekao.com.pl bnpparibas.pl
        bankmillennium.pl aliorbank.pl
        swedbank.se seb.se handelsbanken.se nordea.se lansforsakringar.se dnb.no nordea.no
        sparebank1.no danskebank.dk nordea.dk jyskebank.dk sydbank.dk nykredit.dk op.fi nordea.fi
        danskebank.fi
        csas.cz kb.cz csob.cz moneta.cz fio.cz airbank.cz rb.cz slsp.sk tatrabanka.sk vub.sk
        otpbank.hu bcr.ro bancatransilvania.ro brd.ro nbg.gr alpha.gr eurobank.gr piraeusbank.gr
        isbank.com.tr garantibbva.com.tr akbank.com yapikredi.com.tr ziraatbank.com.tr
        itau.com.br bradesco.com.br santander.com.br bb.com.br caixa.gov.br nubank.com.br
        banamex.com banorte.com santander.com.mx hsbc.com.mx
        onlinesbi.sbi sbi.co.in hdfcbank.com icicibank.com axisbank.com kotak.com
        commbank.com.au westpac.com.au anz.com.au anz.com nab.com.au ing.com.au macquarie.com.au
        bankwest.com.au asb.co.nz anz.co.nz bnz.co.nz westpac.co.nz kiwibank.co.nz
        smbc.co.jp mufg.jp mizuhobank.co.jp rakuten-bank.co.jp japanpost.jp
        kbstar.com shinhan.com wooribank.com kakaobank.com icbc.com.cn ccb.com boc.cn cmbchina.com
        abchina.com dbs.com.sg ocbc.com uob.com.sg hsbc.com.hk hangseng.com
        standardbank.co.za fnb.co.za absa.co.za nedbank.co.za capitecbank.co.za
    """,
    MONEY: """
        paypal.com venmo.com cash.app zellepay.com wise.com revolut.com klarna.com klarna.de
        westernunion.com moneygram.com payoneer.com skrill.com neteller.com dashboard.stripe.com
        squareup.com affirm.com afterpay.com twint.ch satispay.com nexi.it postepay.it blik.com
        paytm.com phonepe.com picpay.com mercadopago.com mercadopago.com.br alipay.com toss.im
        paypay.ne.jp
        schwab.com fidelity.com vanguard.com etrade.com robinhood.com merrilledge.com ml.com
        interactivebrokers.com webull.com wealthsimple.com questrade.com hl.co.uk etoro.com
        traderepublic.com scalable.capital degiro.com degiro.de degiro.nl flatex.de flatex.at
        smartbroker.de swissquote.com swissquote.ch avanza.se nordnet.se nordnet.no nordnet.dk
        zerodha.com groww.in sbisec.co.jp
        coinbase.com kraken.com binance.com binance.us gemini.com bitstamp.net crypto.com
        bitpanda.com blockchain.com okx.com kucoin.com bybit.com bitfinex.com bitvavo.com
        creditkarma.com experian.com equifax.com transunion.com schufa.de
    """,
    HEALTH: """
        mychart.com mychart.org kaiserpermanente.org kp.org healthcare.gov medicare.gov va.gov
        aetna.com cigna.com uhc.com myuhc.com anthem.com bcbs.com humana.com teladoc.com zocdoc.com
        onemedical.com questdiagnostics.com labcorp.com betterhelp.com talkspace.com 23andme.com
        nhs.uk patientaccess.com healthengine.com.au practo.com
        doctolib.de doctolib.fr doctolib.it jameda.de tk.de aok.de barmer.de dak.de ikk-classic.de
        hkk.de kkh.de knappschaft.de debeka.de teleclinic.com zavamed.com elga.gv.at
        gesundheit.gv.at ameli.fr monespacesante.fr fascicolosanitario.gov.it sns24.gov.pt
        pacjent.gov.pl 1177.se helsenorge.no sundhed.dk kanta.fi enabiz.gov.tr
    """,
    STATE: """
        irs.gov ssa.gov login.gov id.me tax.service.gov.uk revenue.ie elster.de
        finanzonline.bmf.gv.at oesterreich.gv.at impots.gouv.fr franceconnect.gouv.fr
        agenciatributaria.gob.es seg-social.es agenziaentrate.gov.it portaldasfinancas.gov.pt
        belastingdienst.nl digid.nl mijnoverheid.nl itsme-id.com podatki.gov.pl skatteverket.se
        skatteetaten.no skat.dk mitid.dk vero.fi turkiye.gov.tr incometax.gov.in uidai.gov.in
        my.gov.au ato.gov.au singpass.gov.sg turbotax.intuit.com hrblock.com
    """,
}
KINDS = {site: kind for kind, sites in LISTS.items() for site in sites.split()}

# Banks with hundreds of branches that each have a site of their own.
BANKS = re.compile(
    r"sparkasse|volksbank|raiffeisen(bank)?|(^|[.-])vr-?bank|creditunion|savingsbank"
    r"|(^|\.)(e|net|web|home|mobile|online)-?banking\.|\.bank$"
)


def kind_of(host: str, more: Iterable[str] = ()) -> str:
    """What makes a host sensitive, or nothing. `more` are sites that the user has added."""
    host = host.strip(".").lower()
    parts = host.split(".")
    for start in range(len(parts)):
        if kind := KINDS.get(".".join(parts[start:])):
            return kind
    if BANKS.search(host):
        return BANK
    return "added" if any(belongs(host, site) for site in more) else ""
