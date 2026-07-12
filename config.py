TAVILY_DOMAIN_WHITELIST: list[str] = []

# Deployment policy hook: when True, queries classified as high-stakes are sent
# through web_search for verification even if the classifier decided they were
# safe to answer from memory. For deployments that cannot afford a wrong answer
# from memory. Default False: routing follows needs_search alone.
FORCE_SEARCH_ON_HIGH_STAKES: bool = False
