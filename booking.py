#!/usr/bin/env python3
"""Запись на Горздраве. Перед запуском заполните настройки ниже."""
from datetime import date, datetime, time as daytime, timezone
import sys
import time
import signal
from pathlib import Path
from urllib.parse import urlparse

import pyotp
from selenium import webdriver
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import TimeoutException, WebDriverException, StaleElementReferenceException, ElementClickInterceptedException

# Время запуска — местное время компьютера. Формат: ГГГГ-ММ-ДД ЧЧ:ММ:СС.
START_AT = ""
APPOINTMENT_DATE = ""
TIME_FROM = "08:00"  # например, "09:00"
TIME_TO = "20:00"    # например, "18:00"; обе границы включительно
LOGIN = ""
PASSWORD = ""   # введите здесь самостоятельно
TOTP_SECRET = ""  # секрет Base32 из приложения-аутентификатора, не текущие 6 цифр
# Вы самостоятельно принимаете согласие на обработку данных и условия отмены,
# показанные Горздравом при оформлении записи.
ACCEPT_PORTAL_TERMS = False

URL = 'https://gorzdrav.spb.ru/service-free-schedule'
RETRY_SECONDS = 15
TEST_SECONDS = 60


class SubmissionUncertain(Exception):
    pass


class TestFinished(Exception):
    pass


def log(msg):
    print(f'[{datetime.now():%H:%M:%S}] {msg}', flush=True)


def validate(test_therapist=False):
    if test_therapist:
        if not PASSWORD or not TOTP_SECRET:
            raise ValueError('Заполните PASSWORD и TOTP_SECRET перед тестом')
        pyotp.TOTP(TOTP_SECRET.replace(' ', '')).now()
        return datetime.now(), date(2026, 12, 22), daytime(0, 0), daytime(23, 59)
    try:
        start = datetime.strptime(START_AT, '%Y-%m-%d %H:%M:%S')
        day = date.fromisoformat(APPOINTMENT_DATE)
        begin = daytime.fromisoformat(TIME_FROM) if TIME_FROM else daytime(0, 0)
        end = daytime.fromisoformat(TIME_TO) if TIME_TO else daytime(23, 59, 59)
    except ValueError as exc:
        raise ValueError('Заполните START_AT, APPOINTMENT_DATE, TIME_FROM и TIME_TO в указанных форматах') from exc
    if begin > end or day < date.today():
        raise ValueError('Проверьте дату приёма и диапазон времени')
    if not PASSWORD or not TOTP_SECRET or not ACCEPT_PORTAL_TERMS:
        raise ValueError('Заполните PASSWORD и TOTP_SECRET и подтвердите условия портала в ACCEPT_PORTAL_TERMS')
    pyotp.TOTP(TOTP_SECRET.replace(' ', '')).now()
    return start, day, begin, end


def visible(driver, selector):
    return [e for e in driver.find_elements(By.CSS_SELECTOR, selector) if e.is_displayed()]


def wait_for(driver, selector, seconds=20):
    return WebDriverWait(driver, seconds, poll_frequency=.3).until(lambda d: next(iter(visible(d, selector)), False))


def safe_click(driver, element, label='элемент'):
    driver.execute_script(
        "arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});",
        element,
    )
    close_selector = (
        '.fancybox-container .js-modal-close, '
        '.fancybox-container .fancybox-close-small, '
        '.fancybox-container [data-fancybox-close], '
        '.fancybox-container .fancybox-button--close'
    )
    deadline = time.monotonic() + 6
    closed = 0
    while True:
        try:
            element.click()
            return
        except ElementClickInterceptedException as exc:
            close = visible(driver, close_selector)
            if close and closed < 3:
                closed += 1
                close[-1].click()
                WebDriverWait(driver, 8, poll_frequency=.2).until(lambda d: not visible(d, close_selector))
                driver.execute_script(
                    "arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});",
                    element,
                )
                deadline = time.monotonic() + 6
                continue
            if time.monotonic() < deadline:
                time.sleep(0.25)
                continue
            shot = Path(__file__).with_name('last_intercept_error.png')
            try:
                driver.save_screenshot(str(shot))
            except Exception:
                pass
            modals = [m.text.strip() for m in visible(driver, '.fancybox-container, .modal') if m.text.strip()]
            raise RuntimeError(
                f'Клик по "{label}" перекрыт; скриншот: {shot}; '
                f'модалки: {modals}; причина: {exc.msg}'
            ) from exc


def click_text(driver, text, tag='*', seconds=20):
    xpath = f'//{tag}[normalize-space(.)={text!r}]'
    element = WebDriverWait(driver, seconds, poll_frequency=.3).until(
        lambda d: next((e for e in d.find_elements(By.XPATH, xpath) if e.is_displayed()), False))
    safe_click(driver, element)


def login(driver):
    log('Открываю Горздрав')
    driver.get('https://gorzdrav.spb.ru/')
    click_text(driver, 'Войти')
    log('Выбираю вход пациента')
    click_text(driver, 'Пациент', 'a')
    log('Жду страницу Госуслуг')
    try:
        def login_form_or_switch(d):
            try:
                fields = visible(d, '#login')
                if fields:
                    return fields[0]
                for el in d.find_elements(By.XPATH, "//button | //a"):
                    label = el.text.strip().lower()
                    if el.is_displayed() and ('войти по паролю' in label or 'логин и пароль' in label or 'логином и паролем' in label):
                        el.click()
                        break
            except StaleElementReferenceException:
                pass
            return False
        WebDriverWait(driver, 25, poll_frequency=.3).until(login_form_or_switch)
        field = wait_for(driver, '#login')
    except TimeoutException as exc:
        buttons = [e.text.strip() for e in driver.find_elements(By.XPATH, '//button | //a') if e.is_displayed() and e.text.strip()]
        raise RuntimeError(f'Форма Госуслуг не появилась: сайт {urlparse(driver.current_url).hostname}, доступные кнопки: {buttons}') from exc
    if urlparse(driver.current_url).hostname != 'esia.gosuslugi.ru':
        raise RuntimeError('Форма входа открыта не на esia.gosuslugi.ru')
    def enter_credentials(d):
        try:
            if not visible(d, '#login') or not visible(d, 'input[type=password]'):
                login_form_or_switch(d)
                return False
            user = visible(d, '#login')[0]
            password = visible(d, 'input[type=password]')[0]
            user.clear()
            user.send_keys(LOGIN)
            password.clear()
            password.send_keys(PASSWORD)
            return True
        except (StaleElementReferenceException, TimeoutException, IndexError):
            return False
    try:
        WebDriverWait(driver, 30, poll_frequency=.5).until(enter_credentials)
    except TimeoutException as exc:
        types = [e.get_attribute('type') for e in visible(driver, 'input')]
        raise RuntimeError(f'Поля входа недоступны; видимые типы полей: {types}') from exc
    click_text(driver, 'Войти', 'button')
    log('Жду запрос кода подтверждения')
    # ESIA может показать другие способы подтверждения; в таком случае скрипт
    # останавливается, а не угадывает форму или не обходит защиту.
    def logged_or_otp(d):
        try:
            if urlparse(d.current_url).hostname == 'gorzdrav.spb.ru':
                return 'logged'
            if urlparse(d.current_url).hostname != 'esia.gosuslugi.ru':
                return False
            inputs = [e for e in visible(d, 'input') if e.get_attribute('type') not in ('hidden', 'password')]
            inputs = [e for e in inputs if e.get_attribute('id') != 'login']
            return inputs if inputs else False
        except StaleElementReferenceException:
            return False
    result = WebDriverWait(driver, 35).until(logged_or_otp)
    if result != 'logged':
        def enter_otp(d):
            try:
                fields = logged_or_otp(d)
                if fields == 'logged':
                    return True
                if not fields:
                    return False
                code = pyotp.TOTP(TOTP_SECRET.replace(' ', '')).now()
                if len(fields) == 1:
                    fields[0].clear()
                    fields[0].send_keys(code)
                elif len(fields) == len(code):
                    for field, digit in zip(fields, code):
                        field.clear()
                        field.send_keys(digit)
                else:
                    raise RuntimeError('Не удалось однозначно определить поля TOTP')
                return True
            except StaleElementReferenceException:
                return False
        WebDriverWait(driver, 20, poll_frequency=.3).until(enter_otp)
        try:
            click_text(driver, 'Продолжить', 'button', seconds=2)
        except TimeoutException:
            pass  # некоторые формы отправляют код автоматически
        WebDriverWait(driver, 35).until(lambda d: urlparse(d.current_url).hostname == 'gorzdrav.spb.ru')
    log('Вход выполнен')


def prepare(driver, test_therapist=False):
    driver.get(URL)
    safe_click(driver, wait_for(driver, '#serviceSelfBtn'))
    driver.find_element(By.TAG_NAME, 'body').send_keys(Keys.ESCAPE)
    if not test_therapist:
        click_text(driver, 'Показать', 'button')
        wait_for(driver, '#all-self-search-field').send_keys('Ремесленная')
    def clinic(d):
        selector = '#serviceSelf > *' if test_therapist else '#serviceAllSelfMoOutput > *'
        for row in visible(d, selector):
            text = row.text.lower()
            if (test_therapist and 'вяземский' in text and 'поликлиника №32' in text) or (not test_therapist and 'онкологической помощи' in text and '19' in text):
                buttons = row.find_elements(By.TAG_NAME, 'button')
                if buttons:
                    return buttons[0]
        return False
    safe_click(driver, WebDriverWait(driver, 20).until(clinic))
    def specialty(d):
        for row in visible(d, '#specialitiesOutput > *'):
            if ('терапевт' if test_therapist else 'онколог') in row.text.lower():
                return next(iter(row.find_elements(By.TAG_NAME, 'button')), False)
        return False
    safe_click(driver, WebDriverWait(driver, 20).until(specialty))
    WebDriverWait(driver, 20).until(
        lambda d: (cards := visible(d, '#doctorsOutput .service-doctor'))
        and all(card.find_elements(By.CSS_SELECTOR, '.service-doctor__title')
                and card.find_element(By.CSS_SELECTOR, '.service-doctor__title').text.strip()
                for card in cards)
    )


def time_rank(value):
    """Утро около 10, вечер после 17:30, затем остальные разрешённые часы."""
    if daytime(13, 0) <= value <= daytime(17, 0):
        return None
    minute = value.hour * 60 + value.minute
    if daytime(9, 0) <= value < daytime(12, 0):
        return (0, abs(minute - 600), minute)
    if value >= daytime(17, 30):
        return (1, minute, minute)
    return (2, min(abs(minute - 600), abs(minute - 1050)), minute)


def open_date(driver, doctor, target):
    toggler = doctor.find_element(By.CSS_SELECTOR, '.js-doctor-toggler')
    safe_click(driver, toggler)
    WebDriverWait(driver, 12).until(lambda d: doctor.find_elements(By.CSS_SELECTOR, '.datepicker-days td.day') and doctor.find_element(By.CSS_SELECTOR, '.datepicker-days').is_displayed())
    calendar = doctor.find_element(By.CSS_SELECTOR, '.datepicker-days')
    millis = int(datetime(target.year, target.month, target.day, tzinfo=timezone.utc).timestamp() * 1000)
    months = ['январь','февраль','март','апрель','май','июнь','июль','август','сентябрь','октябрь','ноябрь','декабрь']
    for _ in range(15):
        cells = calendar.find_elements(By.CSS_SELECTOR, f'td.datepicker-slot[data-date="{millis}"]')
        if cells:
            if 'active' not in (cells[0].get_attribute('class') or '').split():
                safe_click(driver, cells[0])
            return True
        header = calendar.find_element(By.CSS_SELECTOR, '.datepicker-switch').text.lower()
        if header == f'{months[target.month-1]} {target.year}':
            return False
        safe_click(driver, calendar.find_element(By.CSS_SELECTOR, 'th.next'))
    raise RuntimeError('Не удалось открыть месяц приёма')


def book(driver, target, begin, end, dry_run=False):
    doctors = visible(driver, '#doctorsOutput .service-doctor')
    selectable = [doctor for doctor in doctors if any(e.is_displayed() for e in doctor.find_elements(By.CSS_SELECTOR, '.js-doctor-toggler'))]
    log(f'Найдено врачей: {len(doctors)}, с кнопкой выбора: {len(selectable)}')
    if not doctors:
        raise RuntimeError('Список врачей пуст или ещё загружается')
    if not selectable:
        log('Портал не показывает кнопку выбора врача; календарь даты недоступен')
        return False
    candidates = []
    for doctor in selectable:
        doctor_id = doctor.get_attribute('data-doctor-id')
        if not doctor_id:
            raise RuntimeError('У врача нет идентификатора')
        if open_date(driver, doctor, target):
            try:
                WebDriverWait(driver, 4, poll_frequency=.3).until(
                    lambda d: any(e.is_displayed() and e.get_attribute('data-visit-start')
                                  for e in doctor.find_elements(By.CSS_SELECTOR, '.js-slot[data-visit-start]')))
            except TimeoutException:
                pass
            for slot in doctor.find_elements(By.CSS_SELECTOR, '.js-slot[data-visit-start]'):
                if not slot.is_displayed():
                    continue
                raw = slot.get_attribute('data-visit-start')
                dt = datetime.fromisoformat(raw)
                rank = time_rank(dt.time())
                if dt.date() == target and rank is not None and begin <= dt.time() <= end:
                    candidates.append((rank, raw, doctor_id, slot.get_attribute('data-ticket-id')))
        safe_click(driver, doctor.find_element(By.CSS_SELECTOR, '.js-doctor-toggler'))
    if not candidates:
        log('В проверенных календарях нет подходящего времени')
        return False
    candidates.sort()
    rank, chosen, doctor_id, ticket_id = candidates[0]
    log(f'Выбран лучший из подходящих вариантов: {chosen}')
    doctor = driver.find_element(By.CSS_SELECTOR, f'.service-doctor[data-doctor-id="{doctor_id}"]')
    if not open_date(driver, doctor, target):
        log('Талон исчез, повторяю поиск')
        return False
    def chosen_slot(_):
        return next((slot for slot in doctor.find_elements(By.CSS_SELECTOR, '.js-slot[data-ticket-id]')
                     if slot.is_displayed() and slot.get_attribute('data-ticket-id') == ticket_id
                     and slot.get_attribute('data-visit-start') == chosen), False)
    try:
        slot = WebDriverWait(driver, 5, poll_frequency=.3).until(chosen_slot)
    except TimeoutException:
        log('Талон исчез, повторяю поиск')
        return False
    if dry_run:
        log(f'Тест: найден подходящий талон {chosen}, проверяю оформление')
    log('Выбираю слот и перехожу к оформлению')
    safe_click(driver, slot, 'слот времени')
    safe_click(driver, doctor.find_element(By.CSS_SELECTOR, '.service-doctor__sign-up'), 'Записаться')
    safe_click(driver, wait_for(driver, '#checkPatientForm .fill-my-data'), 'Заполнить мои данные')
    form = wait_for(driver, '#checkPatientForm')
    checkbox = form.find_element(By.CSS_SELECTOR, 'input[type=checkbox]')
    if not checkbox.is_selected():
        driver.execute_script('arguments[0].click()', checkbox)
    next_button = WebDriverWait(driver, 15).until(lambda d: next(
        (e for e in form.find_elements(By.TAG_NAME, 'button') if e.text.strip() == 'Далее' and e.is_enabled()), False))
    safe_click(driver, next_button)
    confirm = wait_for(driver, '#setAppointmentButton')
    boxes = [b for b in driver.find_elements(By.CSS_SELECTOR, 'input.js-agreement-checkbox') if 'Я проинформирован о необходимости отменить' in b.find_element(By.XPATH, '..').text]
    if len(boxes) != 1:
        raise RuntimeError('Не удалось однозначно найти подтверждение условий')
    if not boxes[0].is_selected():
        driver.execute_script('arguments[0].click()', boxes[0])
    if dry_run:
        WebDriverWait(driver, 10).until(lambda d: confirm.is_enabled())
        log(f'Тест: форма готова к подтверждению записи на {chosen}; заявку не отправляю')
        return True
    log(f'Отправляю заявку на {chosen}; при неопределённом результате проверьте посещения вручную')
    try:
        safe_click(driver, confirm)
        WebDriverWait(driver, 30).until(lambda d: 'Вы успешно записаны на прием к врачу' in d.find_element(By.TAG_NAME, 'body').text)
    except Exception as exc:
        raise SubmissionUncertain('Результат отправки неясен. Проверьте запись в личном кабинете; повтор не выполнялся') from exc
    log(f'УСПЕХ: запись на {chosen}')
    return True


def main():
    check_start = '--check-start' in sys.argv[1:]
    test_therapist = '--test-therapist' in sys.argv[1:]
    if check_start:
        if not PASSWORD or not TOTP_SECRET:
            raise ValueError('Заполните PASSWORD и TOTP_SECRET перед проверкой')
        now = datetime.now()
        from datetime import timedelta
        start = now if '--now' in sys.argv[1:] else now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        target = date(2026, 12, 22) if test_therapist else date.fromisoformat(APPOINTMENT_DATE)
        begin, end = daytime(0, 0), daytime(23, 59)
    else:
        start, target, begin, end = validate(test_therapist)
    if not check_start and not test_therapist and start <= datetime.now():
        raise ValueError('START_AT должен быть в будущем')
    log(f'Ожидание запуска: {start:%d.%m.%Y %H:%M:%S}')
    while datetime.now() < start:
        time.sleep(min(1, (start - datetime.now()).total_seconds()))
    def timed_out(_signum, _frame):
        raise TestFinished()
    if check_start:
        signal.signal(signal.SIGALRM, timed_out)
        signal.alarm(120)  # предел на вход, до старта отдельной минуты поиска
    deadline = time.monotonic() + 120 if check_start else float('inf')
    test_search_started = False
    try:
        while time.monotonic() < deadline:
            driver = None
            try:
                options = webdriver.FirefoxOptions()
                local_driver = Path(__file__).parent / 'bin' / 'geckodriver'
                driver = webdriver.Firefox(options=options, service=Service(str(local_driver)) if local_driver.exists() else Service())
                driver.set_page_load_timeout(30)
                login(driver)
                prepare(driver, test_therapist)
                if check_start and not test_search_started:
                    test_search_started = True
                    deadline = time.monotonic() + TEST_SECONDS
                    signal.alarm(TEST_SECONDS)
                    log('Тест: начинаю минуту поиска и проверки оформления без записи')
                while time.monotonic() < deadline:
                    log(f'Проверяю номерки на {target:%d.%m.%Y}')
                    if book(driver, target, begin, end, dry_run=check_start):
                        return 0
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        log('Проверка завершена; страница будет загружена заново')
                        time.sleep(min(RETRY_SECONDS, remaining))
                        prepare(driver, test_therapist)
            except SubmissionUncertain:
                raise
            except (WebDriverException, TimeoutException, RuntimeError) as exc:
                log(f'Ошибка до отправки заявки: {type(exc).__name__}; повторяю')
                if isinstance(exc, RuntimeError):
                    log(str(exc))
            finally:
                if driver is not None:
                    driver.quit()
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(RETRY_SECONDS, remaining))
        if check_start:
            log('Тестовая минута завершена; запись не оформлялась')
            return 0
        return 1
    except TestFinished:
        if not test_search_started:
            log('Тест не дошёл до поиска за две минуты; запись не оформлялась')
            return 1
        log('Тестовая минута завершена; запись не оформлялась')
        return 0
    finally:
        signal.alarm(0)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, TimeoutError, TimeoutException, WebDriverException, SubmissionUncertain) as exc:
        log(f'Остановка: {exc}')
        sys.exit(2)
