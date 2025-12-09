import os

from openai import OpenAI

api_key = "MmQ2MWUyYzMtZGUzMC00YzhjLWJiNzgtYzA4MzdlMzY5Y2E5.8d396f90a4e630f2bb6fd73bbfbe9f49"
url = "https://foundation-models.api.cloud.ru/v1"

client = OpenAI(
   api_key=api_key,
   base_url=url
)

response = client.chat.completions.create(
   model="t-tech/T-lite-it-1.0",
   max_tokens=5000,
   temperature=0.5,
   presence_penalty=0,
   top_p=0.95,
   messages=[
      {
            "role": "user",
            "content":"Как написать хороший код?"
      }
   ]
)

print(response.choices[0].message.content)
