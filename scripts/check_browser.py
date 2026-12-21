"""Run against the downloaded HTML demo with networking disabled."""

import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM"))
    page = browser.new_page(viewport={"width": 1440, "height": 920}, offline=True)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(4000)
    page.goto(Path(sys.argv[1]).resolve().as_uri())
    page.wait_for_timeout(600)
    assert not errors, errors
    assert page.locator(".box").count() == 11, page.locator(".box").count()
    page.locator('.eye[title="Скрыть Order Service"]').click()
    page.locator(".box").filter(has_text="Order Service").wait_for(state="hidden")
    page.get_by_text("Показать все").click()
    page.locator(".box").filter(has_text="Order Service").wait_for()
    if len(sys.argv) > 2:
        page.screenshot(path=sys.argv[2])
    edge = page.locator(
        '.react-flow__edge[aria-label="service:orders → cache:redis · read/write"]'
    )
    edge.focus()
    page.keyboard.press("Enter")
    details = page.locator(".connection")
    details.get_by_text("order:{id}").wait_for()
    details.get_by_text("TTL · 300 с").wait_for()
    assert page.locator(".box.active").count() == 2
    page.keyboard.press("Escape")
    details.wait_for(state="hidden")
    page.locator(".box").filter(has_text="Order Service").click()
    page.locator(".flow-jobs").get_by_text("expireUnpaidOrders").wait_for()
    page.locator(".flow-peer").filter(has_text="POST /orders").wait_for()
    page.locator(".flow-target").filter(has_text="orders-db").click()
    page.get_by_text("Открыть ER", exact=False).click()
    page.locator(".field").filter(has_text="user_id").first.wait_for()
    page.locator(".er-label").filter(has_text="ORM").click()
    details.get_by_text("order_id").wait_for()
    page.get_by_label("Закрыть детали связи").click()
    search = page.get_by_placeholder("Сервис, таблица, поле")
    search.fill("total_amount")
    categories = page.locator(".catalog > button[aria-pressed]")
    categories.filter(has_text="Таблицы").click()
    assert page.locator(".db-group details .item").count() == 1
    assert page.locator(".db-group > .object-row .item").count() == 1
    search.fill("no-such-object")
    assert page.locator(".db-group").count() == 0
    categories.filter(has_text="Базы данных").click()
    assert page.locator(".db-group").count() == 0
    search.fill("orders-db")
    assert page.locator(".db-group").count() == 1
    categories.filter(has_text="Базы данных").click()
    search.fill("total_amount")
    page.locator(".catalog .item").click()
    page.locator(".inspect").get_by_text("Report Service", exact=False).first.wait_for()
    page.get_by_text("Анализ влияния").click()
    page.locator('select[aria-label="Направление"]').select_option("in")
    page.locator(".box").filter(has_text="Report Service").wait_for()
    assert not errors, errors
    browser.close()
