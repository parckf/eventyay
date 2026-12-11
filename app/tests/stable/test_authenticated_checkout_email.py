from datetime import timedelta

import pytest
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, Order, Organizer, Product, Quota


@pytest.fixture
def checkout_event(db):
    with scopes_disabled():
        organizer = Organizer.objects.create(name='Checkout Org', slug='checkout-org')
        event = Event.objects.create(
            organizer=organizer,
            name='Checkout Event',
            slug='checkout-event',
            date_from=now() + timedelta(days=30),
            plugins='eventyay.plugins.banktransfer',
            live=True,
            tickets_published=True,
        )
        event.settings.payment_banktransfer__enabled = True
        event.settings.attendee_names_asked = False
        event.settings.invoice_address_asked = False
    with scope(organizer=organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, admission=True)
        quota = Quota.objects.create(event=event, name='Tickets', size=10)
        quota.products.add(product)
    return event


def add_ticket_to_cart(client, event):
    with scope(organizer=event.organizer, event=event):
        product = event.products.get()
    base = f'/{event.organizer.slug}/{event.slug}'
    client.get(f'{base}/')
    client.post(f'{base}/cart/add', {f'item_{product.pk}': '1'})


def update_cart_session(client, **updates):
    session = client.session
    for cart in session['carts'].values():
        cart.update(updates)
    session.save()


@pytest.mark.django_db
def test_authenticated_checkout_locks_email_and_skips_repeat(authenticated_client, user, checkout_event):
    checkout_event.settings.order_email_asked_twice = True
    add_ticket_to_cart(authenticated_client, checkout_event)
    update_cart_session(
        authenticated_client,
        email='stale@other.example',
        contact_form_data={'email': 'stale@other.example'},
    )

    response = authenticated_client.get(f'/{checkout_event.organizer.slug}/{checkout_event.slug}/checkout/questions/')

    assert response.status_code == 200
    contact_form = response.context['contact_form']
    assert contact_form.fields['email'].disabled is True
    assert contact_form.initial['email'] == user.email
    assert 'email_repeat' not in contact_form.fields
    assert 'autofocus' not in contact_form.fields['email'].widget.attrs


@pytest.mark.django_db
def test_authenticated_checkout_enforces_account_email_and_allows_order_links(
    authenticated_client, user, checkout_event
):
    checkout_event.settings.order_email_asked_twice = True
    add_ticket_to_cart(authenticated_client, checkout_event)
    base = f'/{checkout_event.organizer.slug}/{checkout_event.slug}'

    response = authenticated_client.post(
        f'{base}/checkout/questions/',
        {'email': 'finance@company.example'},
    )
    assert response.status_code == 302

    cart_data = next(iter(authenticated_client.session['carts'].values()))
    assert cart_data['email'] == user.email
    assert cart_data['contact_form_data']['email'] == user.email

    response = authenticated_client.post(f'{base}/checkout/payment/', {'payment': 'banktransfer'})
    assert response.status_code == 302

    # Stale session emails must also be ignored on ConfirmStep.
    update_cart_session(
        authenticated_client,
        email='finance@company.example',
        contact_form_data={'email': 'finance@company.example'},
    )

    response = authenticated_client.post(f'{base}/checkout/confirm/', {})
    assert response.status_code == 302

    with scope(organizer=checkout_event.organizer, event=checkout_event):
        order = Order.objects.get(event=checkout_event)
        payment = order.payments.get()
        assert order.email == user.email
        assert order.meta_info_data['contact_form_data']['email'] == user.email

    pay_complete_response = authenticated_client.get(
        f'{base}/order/{order.code}/{order.secret}/pay/{payment.pk}/complete'
    )
    assert pay_complete_response.status_code == 302

    open_response = authenticated_client.get(
        f'{base}/order/{order.code}/{order.secret}/open/{order.email_confirm_hash()}/',
        follow=True,
    )
    assert open_response.status_code == 200


@pytest.mark.django_db
def test_guest_checkout_keeps_email_editable(client, checkout_event):
    checkout_event.settings.require_registered_account_for_tickets = False
    add_ticket_to_cart(client, checkout_event)
    base = f'/{checkout_event.organizer.slug}/{checkout_event.slug}'

    get_response = client.get(f'{base}/checkout/questions/')
    assert get_response.status_code == 200
    assert get_response.context['contact_form'].fields['email'].disabled is False

    post_response = client.post(
        f'{base}/checkout/questions/',
        {'email': 'guest@example.com'},
    )
    assert post_response.status_code == 302
    cart_data = next(iter(client.session['carts'].values()))
    assert cart_data['email'] == 'guest@example.com'
