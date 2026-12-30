from .views import privacy_policy
from .views import assetlinks_json
from .views import manifest_json
from .views import api_contact_view
from django.urls import path
from bookings import views

urlpatterns = [
    path("api/search-rides/", views.api_search_rides, name="api_search_rides"),
    path('privacy-policy/', privacy_policy, name='privacy_policy'),
    path('.well-known/assetlinks.json', assetlinks_json, name='assetlinks_json'),
    path('manifest.json', manifest_json, name='manifest_json'),
    # ---------- Pages ----------
    path('', views.home_view, name='home_view'),
    path('', views.home_view, name='home'),
    path('services/', views.index_view, name='index_view'),
    path("api/rate-booking/", views.submit_booking_rating, name="submit_booking_rating"),
    path('about/', views.about_view, name='about_view'),
    path('contact/', views.contact_view, name='contact_view'),
    path('success/<int:booking_id>/', views.success_view, name='success_view'),
    path('search/', views.search_flights_view, name='search_flights_view'),
    path('competitive/', views.competitive_feature_view, name='competitive_feature'), 
    path('offers/', views.offers_view, name='offers_view'),
    path('ticket/qr/<int:booking_id>/', views.qr_ticket_view, name='qr_ticket_view'),
    path('export/bookings/', views.export_bookings_excel, name='export_bookings_excel'),
    path("forgot-password/", views.forgot_password_view, name="forgot_password"),
    
        
    # ---------- Auth ----------
    path('signup/', views.signup_view, name='signup_view'),
    path('login/', views.login_view, name='login_view'),
    path('logout/', views.logout_view, name='logout_view'),

    # ---------- My bookings / tickets ----------
    path('my-bookings/', views.my_bookings_view, name='my_bookings_view'),
    path('my-trips/', views.my_bookings_view, name='my_bookings'),
    path('ticket/<int:booking_id>/', views.download_ticket_view, name='download_ticket'),

    # Cancel/delete a booking. Your view is: def delete_booking(request, pk)
    path('bookings/delete/<int:pk>/', views.delete_booking, name='delete_booking'),

    # ---------- Feature / testimonial pages ----------
    path('features/trust/', views.trust_feature_view, name='trust_feature'),
    path('features/lightning/', views.lightning_feature_view, name='lightning_feature'),
    path('features/customer/', views.customer_feature_view, name='customer_feature'),
    path('features/competitive/', views.competitive_feature_view, name='competitive_feature'),
    path('features/testimonial/sarah/', views.sarah_testimonial_view, name='sarah_testimonial'),
    path('features/testimonial/alex/', views.alex_testimonial_view, name='alex_testimonial'),
    path('features/testimonial/priya/', views.priya_testimonial_view, name='priya_testimonial'),

    # ---------- Booking & Payment APIs ----------
    path('api/create-order/', views.create_order, name='create_order'),
    path('api/save-booking/', views.save_booking, name='save_booking'),
    path('api/booked-seats/', views.get_booked_seats, name='booked_seats'),
    path('api/initiate-payment/', views.initiate_razorpay_payment, name='initiate_payment'),
    path('api/verify-payment/', views.verify_razorpay_payment, name='verify_payment'),
    path("api/contact/", api_contact_view, name="api_contact"),
    # ---------- Custom dashboard (version 1: *_view functions, booking_id) ----------
    path('custom-dashboard/', views.custom_admin_dashboard, name='custom_admin_dashboard'),
    path('custom-dashboard/add/', views.add_booking_view, name='dashboard_add_booking'),
    path('custom-dashboard/edit/<int:booking_id>/', views.edit_booking_view, name='dashboard_edit_booking'),
    path('custom-dashboard/delete/<int:booking_id>/', views.delete_booking_view, name='dashboard_delete_booking'),

    # ---------- Staff management (version 2: add_booking / edit_booking, pk) ----------
    # Moved from "admin/..." to "staff/..." so they no longer clash with Django admin.
    path('staff/add/', views.add_booking, name='add_booking'),
    path('staff/edit/<int:pk>/', views.edit_booking, name='edit_booking'),

    # ---------- Utilities & Reviews ----------
    path('submit-review/', views.submit_review, name='submit_review'),
    path('contact-message/delete/<int:pk>/', views.delete_contact_message, name='delete_contact_message'),
    path("api/bookings/send-whatsapp/", views.api_send_booking_whatsapp, name="api_send_booking_whatsapp"),
]