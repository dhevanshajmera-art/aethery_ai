
def generate_response(message, history):

    message_lower = message.lower().strip()

    # Basic greetings
    if message_lower in ["hi", "hello", "hey"]:
        return "Hello! I'm Bilge AI. How can I help you today?"

    # Check the previous conversation for context.
    previous_text = " ".join(
        item["content"].lower()
        for item in history
        if item["role"] in ["user", "assistant"]
    )

    # Python-related questions
    if "python" in message_lower:
        return (
            "Python is a high-level programming language. "
            "It is known for its simple syntax and is used in "
            "web development, automation, AI and data science."
        )

    # Follow-up: What is it used for?
    if (
        "what is it used for" in message_lower
        or "what is it use for" in message_lower
        or "its uses" in message_lower
    ):

        if "python" in previous_text:
            return (
                "Python is used for several things:\n\n"
                "1. Web Development - Building websites and APIs.\n"
                "2. Artificial Intelligence - Creating AI applications "
                "and machine learning models.\n"
                "3. Automation - Automating repetitive tasks.\n"
                "4. Data Science - Analyzing and processing data.\n"
                "5. Software Development - Building applications and tools."
            )

        if "javascript" in previous_text:
            return (
                "JavaScript is used to make websites interactive, "
                "build web applications, create backend services "
                "with Node.js and develop cross-platform applications."
            )

    # Follow-up: How does it help in AI?
    if (
        "how does it help in ai" in message_lower
        or "how is it useful in ai" in message_lower
    ):

        if "python" in previous_text:
            return (
                "Python is widely used in AI because it has powerful "
                "libraries and frameworks.\n\n"
                "For example:\n"
                "1. TensorFlow - Building machine learning models.\n"
                "2. PyTorch - Developing and training neural networks.\n"
                "3. Scikit-learn - Traditional machine learning.\n"
                "4. Transformers - Working with modern AI models.\n\n"
                "These tools make it easier to develop AI applications."
            )

    # JavaScript-related questions
    if "javascript" in message_lower:
        return (
            "JavaScript is a programming language used to make websites "
            "interactive. It is also used for backend development."
        )

    # General fallback
    if history:
        return (
            "I can see our previous messages, but I don't have a real AI "
            "model connected yet. I can currently answer only a limited "
            "set of predefined questions."
        )

    return (
        f"I received your message: {message}. "
        "I'm currently running in demo mode."
    )
