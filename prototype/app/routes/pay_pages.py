"""Pages a customer opens from a message, without logging in.

/pay/<token>   the app's own pay page: amount, UPI QR, "Open UPI app" (when there are no Razorpay keys)
/pay/return    where Razorpay sends the customer after paying: the link is checked at once, then thanks
/webhooks/razorpay   Razorpay's notice that a link was paid (hosted app; checked with the webhook secret)
"""

import json
import logging

import segno
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import business, clock, config, paylinks
from app.db import get_db
from app.models import LINK_PAID, PayLink
from app.routes.pages import render

router = APIRouter()
log = logging.getLogger(__name__)


@router.get("/pay/return", response_class=HTMLResponse)
def pay_return(request: Request, db: Session = Depends(get_db)):
    """Razorpay adds razorpay_payment_link_id (and others) to this address. The link's state is asked from
    Razorpay itself, so nothing in the address is trusted."""
    link = paylinks.by_external_id(db, request.query_params.get("razorpay_payment_link_id", ""))
    paid = False
    if link is not None:
        if not paylinks.recently_checked(link, clock.now()):  # reloading this page doesn't call Razorpay each time
            try:
                paylinks.check(db, link)
            except paylinks.RazorpayError as e:
                log.warning("Pay return: %s", e)
        paid = link.status == LINK_PAID
    return render(request, "pay_done.html", {"link": link, "paid": paid, "biz": business.details(db)})


@router.get("/pay/{token}", response_class=HTMLResponse)
def pay_page(token: str, request: Request, db: Session = Depends(get_db)):
    link = db.scalar(select(PayLink).where(PayLink.token == token))
    if link is None:
        raise HTTPException(status_code=404, detail="This pay link doesn't exist.")
    if link.provider == paylinks.PAYLINK_RAZORPAY:
        return render(request, "pay.html", {"link": link, "redirect": link.url, "biz": business.details(db)})
    biz = business.details(db)
    uri = business.upi_uri(biz, link.amount, link.note)
    qr = segno.make(uri, error="m").png_data_uri(scale=8, border=3, dark="black", light="white") if uri else None
    closed = paylinks.page_closed(link, clock.now())
    if closed:
        uri = qr = None
    return render(request, "pay.html", {"link": link, "uri": uri, "qr": qr, "biz": biz, "closed": closed})


@router.post("/webhooks/razorpay", response_class=PlainTextResponse)
async def razorpay_webhook(request: Request, db: Session = Depends(get_db)):
    body = await request.body()
    if not paylinks.valid_webhook(body, request.headers.get("x-razorpay-signature", "")):
        raise HTTPException(status_code=401, detail="bad signature")
    try:
        event = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="not JSON") from None
    if config.razorpay_on():
        try:
            paylinks.handle_webhook(db, event)
        except paylinks.RazorpayError as e:
            log.warning("Razorpay webhook: %s", e)  # the tick checks the link again
    return "ok"
