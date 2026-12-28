
# The Beat Book
### Using News Archives to Recover Newsroom Knowledge

#### Derek Willis
#### Philip Merrill College of Journalism, University of Maryland
#### dpwillis@umd.edu

_This project is funded by a grant from the Scripps Howard Foundation_

When local newsrooms hire a new reporter, that person has to learn about the institutions and individuals who make up the community she is covering. In an ideal situation, veteran colleagues help fill in the gaps and details, offering stories and advice from years of accumulated knowledge. But local news isn't in an ideal situation, and in many cases new reporters have colleagues with only a few years of experience to rely on.

There's no perfect way to replace institutional knowledge when journalists have already moved on, but there's at least a partial answer in a newsroom's own archives. That's the idea behind the Beat Book, a project that uses Large Language Models to turn published news stories into topical guides for reporters.

The Beat Book was first developed in a class at the University of Maryland in the fall of 2025, where students experimented with archives from The Star Democrat, a local newspaper in Easton, Md. After producing a proof of concept version at the conclusion of that course, journalism students Clay Ludwig, Cat Murphy and Ijeoma Opara continued to develop the application and presented it at journalism conferences. The code for the Beat Book is [available on GitHub](https://github.com/NewsAppsUMD/beat-book).

The basic pipeline for building beat books is this: given a collection of stories, the app identifies story topics, uses LLMs (either commercial ones like Anthropic/OpenAI or open weight models from Ollama) to process the stories and draft a guide from them, and then optionally add context by searching the web for related material. The final guide includes a record of that process and citations from the original stories and web research.

Because news archives come in many forms, the Beat Book accepts source materials in multiple formats, including PDF, text, Markdown, JSON, HTML and even Word documents. It's also possible to provide URLs of individual stories that the Beat Book will attempt to scrape.

![Upload materials](images/upload-stories.png)

We've been testing the Beat Book using stories from Chicago Public Media (with permission), so the images here will use the example of stories about a new stadium for the Chicago Bears. After uploading a collection of stories, the Beat Book uses an embeddings model (either a local one or via OpenAI's API) to identify story topics. It doesn't take many stories to create a beat book; you can provide dozens or even hundreds.

![Review stories](images/review-stories.webp)

After the user chooses the story topics for the beat book, along with a target length and writing style, the application creates a first draft by reading the stories and citing them for specific claims. This is where the choice of models is important; using commercial models such as ChatGPT or Claude means that the text gets sent to those providers, with whatever retention policy a user has in place. In testing, open-weight models including from providers such as Qwen, GLM and Kimi have shown that they can produce useful guides.

The default length for a beat book is about 2,000 words, but users can pick shorter or longer options, and can choose or avoid bullet points depending on the situation. The Beat Book will try to match specific claims in the draft to the stories you provide and will tell you how many claims were added through web research. It also will separate analysis and story ideas from claims linked to stories.

![Initial beat book](images/initial-book.png)

You can see what gets added at each step of the process, too. Beat books can take anywhere from 1 to 5 minutes to complete, depending on the amount of source material and the models involved.

![How this book was made](images/build-record.png)

When the beat book cites a source from the original stories, clicking on it opens a side pane that takes you to the portion of story with that reference. Users can read the full story if they like.

![Citing sources](images/citation.png)

The same applies for citations based on web research, if enabled. In those cases, the side pane describes how it verified the information and includes the relevant passage from the source, along with a link to the external website.

![Citing web research](images/web-research.png)

Finally, users can update their beat books by adding additional stories or having the Beat Book do more web research. This makes it possible to extend beat books as events change over time. This was one of the most requested features when the Beat Book was shown at journalism conferences and in other gatherings.

There are two ways to run the Beat Book: [download the code from GitHub](https://github.com/NewsAppsUMD/beat-book) and provide the credentials necessary, or via [the demo site on Fly.io](https://beat-book-demo.fly.dev/). For the latter, you'll need two things: an invite code and an Anthropic API key (the demo site currently only uses Claude Sonnet 5.6 for drafting its beat books, although we do provide OpenAI embedding at no cost to users). To get an invite code, email Derek Willis at dpwillis@umd.edu.