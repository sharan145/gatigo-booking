from django import forms
from django.contrib.auth.models import User

class UserRegistrationForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput(attrs={
        'class': 'w-full p-2 border rounded-lg text-xs',
        'placeholder': 'Enter secure password'
    }))
    phone_number = forms.CharField(
        max_length=15, 
        widget=forms.TextInput(attrs={
            'class': 'w-full p-2 border rounded-lg text-xs',
            'placeholder': '+91XXXXXXXXXX'
        }),
        help_text="Enter phone number with country code"
    )

    class Meta:
        model = User
        fields = ['username', 'email', 'phone_number', 'password']
        widgets = {
            'username': forms.TextInput(attrs={'class': 'w-full p-2 border rounded-lg text-xs', 'placeholder': 'Username'}),
            'email': forms.EmailInput(attrs={'class': 'w-full p-2 border rounded-lg text-xs', 'placeholder': 'name@example.com'}),
        }

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data['password'])
        if commit:
            user.save()
        return user