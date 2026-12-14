
# ==========================================
# BILGE AI - PYTHON BACKEND LEARNING
# ==========================================


# 1. VARIABLES AND DATA TYPES

app_name = "Bilge AI"
language = "Python"
version = 1.0
backend_ready = False

print("Application:", app_name)
print("Language:", language)
print("Version:", version)
print("Backend ready:", backend_ready)


# 2. FUNCTIONS

def welcome():
    print("\nWelcome to Bilge AI!")
    print("Your AI assistant is getting ready.")


welcome()


# 3. FUNCTIONS WITH PARAMETERS AND RETURN VALUES

def calculate_total(val1, val2):
    return val1 + val2


total = calculate_total(150, 250)
print("\nTotal:", total)


# 4. LISTS

models = ["GPT", "Gemini", "Llama"]

# Add an item
models.append("Claude")

# Display all models
print("\nAvailable AI models:")

for model in models:
    print(model)


# 5. DICTIONARIES

user = {
    "name": "Alex",
    "message": "Explain Python",
    "model": "automatic"
}

print("\nUser information:")
print("Name:", user["name"])
print("Message:", user["message"])
print("Selected model:", user["model"])

# Update dictionary
user["model"] = "GPT"
user["active"] = True


# 6. CONDITIONAL STATEMENTS

if user["active"]:
    print("\nUser is active.")
else:
    print("\nUser is inactive.")


# 7. LOOPS

print("\nCounting:")

for number in range(1, 4):
    print(number)


# 8. WHILE LOOP

count = 1

while count <= 3:
    print("Attempt:", count)
    count += 1


# 9. PROCESSING A USER MESSAGE

def process_message(message):
    response = "Bilge received: " + message
    return response


user_message = "What is Python?"

response = process_message(user_message)

print("\nUser message:", user_message)
print("Response:", response)


# 10. EXCEPTION HANDLING

try:
    number = int("100")
    print("\nNumber:", number)

except ValueError:
    print("Invalid number entered.")


# ==========================================
# END OF PYTHON BASICS
# ==========================================

print("\nBilge AI Python basics completed!")
